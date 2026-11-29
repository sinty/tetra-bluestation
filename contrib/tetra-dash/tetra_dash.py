#!/usr/bin/env python3
"""
tetra-dash — панель наблюдения и управления базовой станцией TETRA.

Три сервера в одном процессе:

  :9001  телеметрия   сабпротокол bluestation-telemetry-v1   станция -> мы
  :9002  управление   сабпротокол bluestation-control-v1     мы <-> станция
  :8088  браузер      HTML + WebSocket /ws

Станция подключается к нам сама: в её конфигурации секции [telemetry]
и [command] задают host/port, а слушаем здесь мы. Кадры бинарные, внутри JSON —
внешне тегированные enum'ы serde, например {"MsRegistration":{"issi":1234567}}.

Телеметрия отдаёт всего четыре события (регистрация, дерегистрация, привязка
и отвязка групп). Этого мало для полезной панели, поэтому состояние Brew
и групповые вызовы дочитываются из журнала systemd — источник каждой строки
показан в интерфейсе, чтобы структурные данные не путались с разбором текста.

Все адреса, пароли и идентификаторы — в /etc/tetra-lab.conf.
"""

import asyncio
import base64
import hmac
import json
import os
import re
import secrets
import shlex
import syslog
import sys
import time
from collections import deque

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response
from system_metrics import SystemMetrics

CONF_PATH = os.environ.get("TETRA_LAB_CONF", "/etc/tetra-lab.conf")

TELEMETRY_PROTOCOL = "bluestation-telemetry-v1"
CONTROL_PROTOCOL = "bluestation-control-v1"

MAX_EVENTS = 300
ANSI = re.compile(r"\x1b\[[0-9;]*m")


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

def load_conf(path):
    """Читает файл присваиваний shell. Полноценный разбор не нужен:
    формат намеренно простой, чтобы его читали и sh, и Python."""
    conf = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                if not key.isidentifier():
                    continue
                try:
                    parts = shlex.split(value, comments=True)
                except ValueError:
                    continue
                conf[key] = parts[0] if parts else ""
    except OSError as e:
        print(f"tetra-dash: не читается {path}: {e}", file=sys.stderr)
    return conf


CONF = load_conf(CONF_PATH)


def cfg(key, default=""):
    return CONF.get(key, default)


def cfg_int(key, default):
    try:
        return int(CONF.get(key, default))
    except (TypeError, ValueError):
        return default


NOTIFY_URL = cfg("NOTIFY_URL")
NOTIFY_PREFIX = cfg("NOTIFY_PREFIX")
STATION_UNIT = cfg("STATION_UNIT", "bluestation-bs.service")
STATION_FLAG = cfg("STATION_FLAG", "/var/lib/tetra-lab/station-wanted")
DASH_BIND = cfg("DASH_BIND", "127.0.0.1")
HTTP_PORT = cfg_int("DASH_HTTP_PORT", 8088)
TELEMETRY_PORT = cfg_int("DASH_TELEMETRY_PORT", 9001)
CONTROL_PORT = cfg_int("DASH_CONTROL_PORT", 9002)
DASH_USER = cfg("DASH_USER")
DASH_PASSWORD = cfg("DASH_PASSWORD")
SDS_SOURCE_ISSI = cfg_int("SDS_SOURCE_ISSI", 0)

# Дежурная строка на экране рации: кто сейчас вещает
HOME_DISPLAY = cfg("HOME_DISPLAY", "0").lower() not in ("", "0", "no", "off")
HOME_DISPLAY_TEXT = cfg("HOME_DISPLAY_TEXT", "{call} {issi}")
HOME_DISPLAY_IDLE = cfg("HOME_DISPLAY_IDLE", "")
HOME_DISPLAY_HOLD = cfg_int("HOME_DISPLAY_HOLD", 20)
# Куда слать строку: 16777215 (0x00FFFFFF) — широковещательно всем рациям
# в соте, как это делает FlowStation. 0 — каждой зарегистрированной лично.
HOME_DISPLAY_DEST = cfg_int("HOME_DISPLAY_DEST", 0x00FFFFFF)
# Раскладка байтов: sdstl — с заголовком SDS-TL (как FlowStation),
# raw — только протокол и текст (как в библиотеке tetra_pei).
HOME_DISPLAY_LAYOUT = cfg("HOME_DISPLAY_LAYOUT", "sdstl")
HOME_DISPLAY_PID = cfg_int("HOME_DISPLAY_PID", 0xDC)

# Имя говорящего в самом вызове (SS-TPI): панель сообщает станции позывные,
# станция вкладывает позывной в D-SETUP, и рация подписывает им вызов
TALKER_NAMES = cfg("TALKER_NAMES", "0").lower() not in ("", "0", "no", "off")
TALKER_NAME_TEXT = cfg("TALKER_NAME_TEXT", "{call}")
TX_WATCHDOG_MISSES = cfg_int("TX_WATCHDOG_MISSES", 500)
TX_WATCHDOG_COOLDOWN = cfg_int("TX_WATCHDOG_COOLDOWN", 600)
STARTUP_GRACE = cfg_int("TX_WATCHDOG_GRACE", 180)
PLUTO_HOST = cfg("PLUTO_HOST")
TEMP_INTERVAL = cfg_int("PLUTO_TEMP_INTERVAL", 30)
TEMP_HISTORY = cfg("PLUTO_TEMP_HISTORY", "/var/lib/tetra-lab/pluto-temp.json")
TEMP_POINTS = cfg_int("PLUTO_TEMP_POINTS", 720)
# История температуры самой машины — тот же шаг и та же длина, что у Pluto
HOST_TEMP_HISTORY = cfg("HOST_TEMP_HISTORY", "/var/lib/tetra-lab/host-temp.json")
CALLSIGN_URL = cfg("CALLSIGN_URL")
CALLSIGN_CACHE = cfg("CALLSIGN_CACHE", "/var/lib/tetra-lab/callsigns.json")
DL_FREQ = cfg("DL_FREQ_MHZ", "?")
UL_FREQ = cfg("UL_FREQ_MHZ", "?")

# Сессионный маркер: браузер получает его печеньем после Basic-аутентификации.
# Нужен потому, что JS не может добавить заголовок Authorization к WebSocket,
# а печенье к тому же origin браузер отправляет сам.
SESSION_TOKEN = secrets.token_urlsafe(24)
AUTH_REQUIRED = bool(DASH_PASSWORD)

HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dash.html")
ASSETS = {
    "/": (HTML_PATH, "text/html; charset=utf-8"),
    "/index.html": (HTML_PATH, "text/html; charset=utf-8"),
    "/dash.css": (os.path.join(os.path.dirname(HTML_PATH), "dash.css"), "text/css; charset=utf-8"),
    "/dash.js": (os.path.join(os.path.dirname(HTML_PATH), "dash.js"), "text/javascript; charset=utf-8"),
}


def now():
    return time.time()


# ---------------------------------------------------------------------------
# Состояние
# ---------------------------------------------------------------------------

class State:
    """Всё наблюдаемое состояние. Один процесс, одна петля asyncio —
    блокировки не нужны."""

    def __init__(self):
        self.started = now()
        self.system = {}
        self.telemetry_link = False
        self.control_link = False
        self.backhaul = "неизвестно"
        self.station = "неизвестно"      # из systemctl is-active
        self.station_wanted = False      # флаговый файл
        self.station_busy = ""           # "запускается" / "останавливается"
        self.station_since = 0.0         # когда станция стала active
        self.subscribers = {}
        self.events = deque(maxlen=MAX_EVENTS)
        # Держим больше, чем показываем: сводка качества считается за час,
        # а в оживлённой группе это под сотню передач.
        self.calls = deque(maxlen=300)
        self.browsers = set()
        self.pending = {}
        self.next_handle = 1
        self.control_ws = None

    # Строки, которых бывает много и которые уже есть в журнале станции:
    # дублировать их незачем.
    NOISY = {"call", "mm", "callsign"}

    def event(self, kind, text, source):
        item = {"ts": now(), "kind": kind, "text": text, "source": source}
        self.events.appendleft(item)
        # Дублируем в системный журнал. Без этого действия панели —
        # в том числе перезапуски станции сторожем — не оставляют следа
        # нигде, кроме её собственной памяти, и после перезапуска панели
        # пропадают бесследно. Однажды это стоило часа поисков.
        if kind not in self.NOISY:
            try:
                syslog.syslog(syslog.LOG_WARNING if kind == "error" else syslog.LOG_INFO,
                              f"[{source}] {text}")
            except Exception:
                pass
        return item


syslog.openlog("tetra-dash", syslog.LOG_PID, syslog.LOG_DAEMON)
STATE = State()


# ---------------------------------------------------------------------------
# Уведомления наружу — тем же URL, что и у скриптов станции
# ---------------------------------------------------------------------------

async def notify(text):
    if not NOTIFY_URL:
        return
    msg = f"{NOTIFY_PREFIX}{text}"
    enc = "".join(f"%{b:02x}" for b in msg.encode("utf-8"))
    url = NOTIFY_URL.replace("{message}", enc)
    try:
        proc = await asyncio.create_subprocess_exec(
            "curl", "-s", "-m", "10", "-o", "/dev/null", url,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()
    except Exception:
        pass  # уведомление — диагностика, оно не имеет права ничего ломать


# ---------------------------------------------------------------------------
# Рассылка в браузеры
# ---------------------------------------------------------------------------

def snapshot():
    return {
        "type": "snapshot",
        "telemetry_link": STATE.telemetry_link,
        "control_link": STATE.control_link,
        "backhaul": STATE.backhaul,
        "station": STATE.station,
        "station_wanted": STATE.station_wanted,
        "station_busy": STATE.station_busy,
        "dl_freq": DL_FREQ,
        "ul_freq": UL_FREQ,
        "sds_source": SDS_SOURCE_ISSI,
        "home_display": {"automatic": HOME_DISPLAY, "pid": HOME_DISPLAY_PID,
                         "layout": HOME_DISPLAY_LAYOUT, "dest": HOME_DISPLAY_DEST},
        "uptime": now() - STATE.started,
        "system": STATE.system,
        "subscribers": [
            {"issi": issi, "call": callsign_of(issi), **info}
            for issi, info in sorted(STATE.subscribers.items())
        ],
        "callsigns": {str(i): r.get("call") for i, r in CALLSIGNS.items() if r.get("call")},
        "callsign_cache": len(CALLSIGNS),
        "temps": list(TEMPS),
        "temp_now": TEMPS[-1] if TEMPS else None,
        "host_name": os.uname().nodename,
        "host_temps": list(HOST_TEMPS),
        "host_now": HOST_TEMPS[-1] if HOST_TEMPS else None,
        "tx_misses": tx_miss_rate(),
        "calls": list(STATE.calls)[:50],
        "net_quality": net_quality(),
        "events": list(STATE.events)[:120],
    }


async def broadcast():
    if not STATE.browsers:
        return
    payload = json.dumps(snapshot(), ensure_ascii=False)
    dead = []
    for ws in list(STATE.browsers):
        try:
            await ws.send(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        STATE.browsers.discard(ws)


async def system_poller():
    sampler = SystemMetrics()
    while True:
        STATE.system = await asyncio.to_thread(sampler.collect)
        await broadcast()
        await asyncio.sleep(5)


# ---------------------------------------------------------------------------
# Управление станцией
# ---------------------------------------------------------------------------

async def systemctl(verb):
    """Пуск и останов разрешены правилом polkit ровно для этого юнита.
    --no-block обязателен: старт занимает до трёх минут (ExecStartPre ждёт
    Pluto, ExecStartPost ждёт Brew), и держать на нём запрос браузера нельзя."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "systemctl", verb, "--no-block", STATION_UNIT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode != 0:
            return False, err.decode("utf-8", "replace").strip() or "неизвестная ошибка"
        return True, ""
    except Exception as e:
        return False, str(e)


async def station_control(action):
    if STATE.station_busy:
        return {"ok": False, "error": f"уже {STATE.station_busy}, подождите"}

    if action == "start":
        try:
            # Флаг ставим ПЕРЕД запуском: ConditionPathExists проверяется
            # при каждой попытке, включая автоматические перезапуски.
            open(STATION_FLAG, "w").close()
            # Сразу на диск: на SD-карте ФС сбрасывает изменения раз в 10 минут,
            # и решение оператора не должно пропасть при отключении питания.
            os.sync()
        except OSError as e:
            return {"ok": False, "error": f"не записать флаг {STATION_FLAG}: {e}"}

        STATE.station_busy = "запускается"
        STATE.event("control", "оператор запустил станцию", "панель")
        await broadcast()
        ok, err = await systemctl("start")
        if not ok:
            STATE.station_busy = ""
            STATE.event("error", f"запуск не удался: {err}", "панель")
            return {"ok": False, "error": err}
        await notify("оператор запустил станцию с панели")
        return {"ok": True}

    if action == "stop":
        STATE.station_busy = "останавливается"
        STATE.event("control", "оператор остановил станцию", "панель")
        await broadcast()
        ok, err = await systemctl("stop")
        if not ok:
            STATE.station_busy = ""
            STATE.event("error", f"останов не удался: {err}", "панель")
            return {"ok": False, "error": err}
        # Флаг снимаем ПОСЛЕ останова: иначе Restart=always успел бы
        # передумать между удалением файла и командой стоп.
        try:
            os.unlink(STATION_FLAG)
            os.sync()
        except FileNotFoundError:
            pass
        except OSError as e:
            return {"ok": False, "error": f"станция остановлена, но флаг не снят: {e}"}
        await notify("оператор остановил станцию с панели, автозапуск выключен")
        return {"ok": True}

    return {"ok": False, "error": f"неизвестное действие {action}"}


async def power_off():
    """Выключение машины кнопкой в панели.

    Станцию отдельно не останавливаем: systemd при выключении сам штатно
    гасит все юниты по порядку, включая ExecStopPost станции. Флаг «станция
    нужна» не трогаем — после включения питания всё вернётся как было.

    Включить машину обратно можно только физически, поэтому уведомление
    уходит ДО команды: потом сети уже не будет. Право на выключение даёт
    правило polkit, sudo не нужен.
    """
    if STATE.station_busy:
        return {"ok": False, "error": f"станция {STATE.station_busy}, подождите"}
    STATE.station_busy = "выключается питание"
    STATE.event("control", "оператор выключает питание машины", "панель")
    await broadcast()
    await notify("оператор выключил питание с панели. Включить обратно — только "
                 "переподключением питания")
    try:
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "poweroff",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(err.decode("utf-8", "replace").strip() or "неизвестная ошибка")
    except Exception as e:
        STATE.station_busy = ""
        STATE.event("error", f"выключение не удалось: {e}", "панель")
        await notify(f"выключение питания не удалось: {e}")
        return {"ok": False, "error": str(e)}
    return {"ok": True}


async def backhaul_socket_up():
    """Есть ли у станции установленное TLS-соединение с ядром сети.
    Тот же признак, по которому докладывает об удачном старте bs-poststart.sh:
    сокет — это факт, а строка в логе — только память о прошлом."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ss", "-tn", "state", "established",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        for line in out.decode("utf-8", "replace").splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[-1].endswith(":443"):
                return True
    except Exception:
        pass
    return False


async def station_watcher():
    """Опрашивает systemd. Права не нужны: is-active доступен всем."""
    while True:
        try:
            proc = await asyncio.create_subprocess_exec(
                "systemctl", "is-active", STATION_UNIT,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await proc.communicate()
            active = out.decode().strip() or "unknown"

            wanted = os.path.exists(STATION_FLAG)
            changed = (active != STATE.station or wanted != STATE.station_wanted)

            # Снимаем «запускается», когда systemd договорил
            if STATE.station_busy == "запускается" and active in ("active", "failed"):
                STATE.station_busy = ""
                changed = True
            elif STATE.station_busy == "останавливается" and active in ("inactive", "failed"):
                STATE.station_busy = ""
                changed = True

            # Состояние магистрали берём по факту установленного сокета, а не
            # из журнала: журнал читается только с момента запуска панели,
            # поэтому после её перезапуска давно поднятая связь выглядела бы
            # как «ждём подключения» навсегда.
            backhaul = "станция не работает" if active != "active" else (
                "подключён" if await backhaul_socket_up() else "нет связи")
            if backhaul != STATE.backhaul:
                STATE.backhaul = backhaul
                changed = True

            if active == "active" and STATE.station != "active":
                STATE.station_since = now()
            STATE.station = active
            STATE.station_wanted = wanted
            if changed:
                await broadcast()
        except Exception:
            pass
        await asyncio.sleep(3)


# ---------------------------------------------------------------------------
# Телеметрия
# ---------------------------------------------------------------------------

def apply_telemetry(event):
    (name, body), = event.items()
    issi = body.get("issi")
    sub = STATE.subscribers.setdefault(
        issi, {"groups": [], "since": now(), "last_seen": now()}
    )
    sub["last_seen"] = now()

    if name == "MsRegistration":
        sub["since"] = now()
        STATE.event("reg", f"рация {issi} зарегистрировалась", "телеметрия")
    elif name == "MsDeregistration":
        STATE.subscribers.pop(issi, None)
        STATE.event("dereg", f"рация {issi} отключилась", "телеметрия")
    elif name == "MsGroupAttach":
        gssis = body.get("gssis", [])
        for g in gssis:
            if g not in sub["groups"]:
                sub["groups"].append(g)
        STATE.event("attach", f"{issi} встала на группы {gssis}", "телеметрия")
    elif name == "MsGroupDetach":
        gssis = body.get("gssis", [])
        sub["groups"] = [g for g in sub["groups"] if g not in gssis]
        STATE.event("detach", f"{issi} снялась с групп {gssis}", "телеметрия")
    else:
        STATE.event("other", f"неизвестное событие {name}: {body}", "телеметрия")


async def telemetry_handler(ws):
    STATE.telemetry_link = True
    STATE.event("link", "станция подключилась к телеметрии", "сервис")
    # Станция не повторяет события о тех, кто зарегистрировался раньше нас
    await resync_subscribers()
    await broadcast()
    try:
        async for message in ws:
            if isinstance(message, str):
                continue
            try:
                apply_telemetry(json.loads(message))
            except Exception as e:
                STATE.event("error", f"разбор телеметрии: {e}", "сервис")
            await broadcast()
    except Exception:
        # Станцию перезапустили или связь оборвалась — это штатное событие,
        # разбираем его в finally, а не простынёй трассировки в журнале.
        pass
    finally:
        STATE.telemetry_link = False
        # Список НЕ чистим: рации остаются в соте и при оборванной телеметрии.
        # Достоверность восстановит пересказ журнала при следующем подключении.
        STATE.event("link", "телеметрия отключилась", "сервис")
        await broadcast()


# ---------------------------------------------------------------------------
# Управление станцией по Brew-подобному каналу: SDS
# ---------------------------------------------------------------------------

async def control_handler(ws):
    STATE.control_link = True
    STATE.control_ws = ws
    NAMES_SENT.clear()      # станция перезапускалась и имена забыла
    STATE.event("link", "станция подключилась к каналу управления", "сервис")
    await broadcast()
    try:
        async for message in ws:
            if isinstance(message, str):
                continue
            try:
                (name, body), = json.loads(message).items()
                fut = STATE.pending.pop(body.get("handle"), None)
                if fut and not fut.done():
                    fut.set_result(body)
                if name == "SetTalkerNameResponse" and body.get("success"):
                    continue    # их сотни подряд, в ленте событий им не место
                STATE.event("control", f"ответ станции {name}: {body}", "управление")
            except Exception as e:
                STATE.event("error", f"разбор ответа управления: {e}", "сервис")
            await broadcast()
    except Exception:
        pass  # см. telemetry_handler
    finally:
        STATE.control_link = False
        STATE.control_ws = None
        STATE.event("link", "канал управления отключился", "сервис")
        await broadcast()


_sds_mr = 0   # номер сообщения SDS-TL, 0…255 по кругу


def build_text_sdu(text):
    """Preserve text exactly. DCS 1 is ASCII; DCS 0x1A is UCS-2 BE."""
    if not isinstance(text, str):
        raise ValueError("текст должен быть строкой")
    if any(ord(c) > 0xFFFF or 0xD800 <= ord(c) <= 0xDFFF for c in text):
        raise ValueError("UCS-2 не поддерживает эмодзи и символы вне основной таблицы Unicode")
    try:
        return bytes([0x01]) + text.encode("ascii")
    except UnicodeEncodeError:
        return bytes([0x1A]) + text.encode("utf-16-be")


def build_sds_text(text):
    """Текстовое сообщение SDS-TL (ETSI EN 300 392-2, п. 29.4):

        0x82     протокол «текст через SDS-TL»
        0x00     SDS-TRANSFER: тип 0000, отчёт о доставке не нужен,
                 без короткого отчёта, без хранения и пересылки
        MR       номер сообщения
        кодировка: 0x01 — ISO 8859-1 (латиница), 0x1A — UCS-2 (кириллица,
                 вдвое длиннее); старший бит — «есть метка времени», у нас 0
        текст

    Раньше здесь не было байтов SDS-TRANSFER и номера: за 0x82 сразу шла
    кодировка. Рация пакет принимала и подтверждала на канальном уровне,
    но разобрать не могла и молча выбрасывала — на экране ничего.
    """
    global _sds_mr
    _sds_mr = (_sds_mr + 1) % 256
    head = bytes([0x82, 0x00, _sds_mr])
    return head + build_text_sdu(text)


async def send_sds_payload(dest_ssi, payload, dest_is_group=False, note=None, source_ssi=None):
    """Отдать станции готовое тело SDS.

    Тело панель собирает сама, поэтому одним путём уходят и текстовые
    сообщения, и дежурная строка на экран рации — у них разный протокол.
    """
    if STATE.control_ws is None:
        return {"ok": False, "error": "канал управления не подключён"}

    source_ssi = SDS_SOURCE_ISSI if source_ssi is None else source_ssi
    try:
        source_ssi = int(source_ssi)
    except (TypeError, ValueError):
        return {"ok": False, "error": "неверный ISSI отправителя"}
    if source_ssi != SDS_SOURCE_ISSI and source_ssi not in STATE.subscribers:
        return {"ok": False, "error": "отправитель должен быть настроенным ISSI панели или зарегистрированной рацией"}

    if len(payload) * 8 > 2047:
        return {"ok": False, "error": f"слишком длинно: {len(payload)} байт, "
                                      f"предел станции 2047 бит"}

    handle = STATE.next_handle
    STATE.next_handle += 1

    cmd = {"SendSds": {
        "handle": handle,
        "source_ssi": source_ssi,
        "dest_ssi": dest_ssi,
        "dest_is_group": dest_is_group,
        "len_bits": len(payload) * 8,
        "payload": list(payload),
    }}

    fut = asyncio.get_running_loop().create_future()
    STATE.pending[handle] = fut
    try:
        await STATE.control_ws.send(json.dumps(cmd).encode())
    except Exception:
        STATE.pending.pop(handle, None)
        fut.cancel()
        return {"ok": False, "error": "канал управления отключился до отправки команды"}
    if note:
        STATE.event("sds", note, "управление")

    try:
        body = await asyncio.wait_for(fut, timeout=10)
    except asyncio.TimeoutError:
        STATE.pending.pop(handle, None)
        return {"ok": False, "error": "станция не ответила за 10 с"}
    except asyncio.CancelledError:
        STATE.pending.pop(handle, None)
        raise

    if not body.get("success"):
        return {"ok": False,
                "error": "БС не приняла пакет; проверьте регистрацию получателя"}
    # This response precedes radio/LLC delivery. Never label it as a receipt.
    return {"ok": True, "accepted": True, "delivery": "unconfirmed",
            "handle": handle, "source": source_ssi, "dest": dest_ssi,
            "is_group": dest_is_group, "len_bits": len(payload) * 8}


async def send_sds(dest_ssi, text, dest_is_group=False, source_ssi=None):
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "error": "пустой текст"}
    try:
        payload = build_sds_text(text)
    except ValueError as error:
        return {"ok": False, "error": str(error)}
    return await send_sds_payload(
        dest_ssi, payload, dest_is_group,
        source_ssi=source_ssi,
        note=f"SDS {SDS_SOURCE_ISSI if source_ssi is None else source_ssi} -> {dest_ssi}: {text!r}")


# ---------------------------------------------------------------------------
# Имя говорящего в вызове: SS-TPI
# ---------------------------------------------------------------------------
#
# Штатная услуга стандарта (EN 300 392-12-3): вместе с номером говорящего сеть
# передаёт его имя, до 15 знаков. Имя едет внутри D-SETUP, поэтому появляется
# в окне вызова сразу и не требует адресной книги в рации. Станция позывных не
# знает — их сообщает панель командой SetTalkerName из своего кэша. После
# перезапуска станции таблица у неё пуста, поэтому при каждом подключении
# канала управления панель пересылает всё заново.

# Стандарт разрешает 15 знаков, но D-SETUP обязан поместиться в один слот:
# с девятью знаками станция откладывает его бесконечно, и вызов не доходит
TALKER_NAME_MAX = 8
NAMES_SENT = {}             # issi -> имя, уже переданное станции


def talker_name_of(issi):
    rec = CALLSIGNS.get(issi) or {}
    if not rec.get("call"):
        return ""
    try:
        text = TALKER_NAME_TEXT.format(call=rec["call"], issi=issi,
                                       name=rec.get("name") or "")
    except (KeyError, IndexError, ValueError):
        text = rec["call"]
    text = text.encode("latin-1", "ignore").decode("latin-1").strip()
    return text[:TALKER_NAME_MAX]


async def set_talker_name(issi, name, wait=True):
    if STATE.control_ws is None:
        return {"ok": False, "error": "канал управления не подключён"}
    handle = STATE.next_handle
    STATE.next_handle += 1
    cmd = {"SetTalkerName": {"handle": handle, "ssi": int(issi), "name": name}}
    fut = None
    if wait:
        fut = asyncio.get_running_loop().create_future()
        STATE.pending[handle] = fut
    await STATE.control_ws.send(json.dumps(cmd).encode())
    NAMES_SENT[int(issi)] = name
    if fut is None:
        return {"ok": True}
    try:
        body = await asyncio.wait_for(fut, timeout=10)
    except asyncio.TimeoutError:
        STATE.pending.pop(handle, None)
        return {"ok": False, "error": "станция не ответила за 10 с — "
                                      "похоже, она собрана без поддержки имён"}
    return {"ok": bool(body.get("success"))}


async def talker_names_sync():
    """Держит таблицу имён в станции равной кэшу позывных."""
    if not TALKER_NAMES:
        return
    while True:
        await asyncio.sleep(3)
        if STATE.control_ws is None:
            continue
        todo = [(i, talker_name_of(i)) for i in list(CALLSIGNS)]
        todo = [(i, n) for i, n in todo if n and NAMES_SENT.get(i) != n]
        if not todo:
            continue
        try:
            for n_sent, (issi, name) in enumerate(todo, 1):
                await set_talker_name(issi, name, wait=False)
                if n_sent % 20 == 0:
                    await asyncio.sleep(0.2)    # не забивать канал управления
            STATE.event("callsign", f"станции передано имён: {len(todo)}", "управление")
        except Exception as e:
            STATE.event("error", f"передача имён станции: {e}", "сервис")


# ---------------------------------------------------------------------------
# Дежурная строка на экране рации: кто вещает
# ---------------------------------------------------------------------------
#
# Тот же SDS-TL, но протокол 220 (0xDC) вместо 130: рация показывает текст
# на дежурном экране, а не как входящее сообщение. Механизм взят из
# FlowStation (YO6RZV, Apache-2.0) — там строку рассылают широковещательно
# на GSSI 0x00FFFFFF. Наша станция такой SDS не пропустит: она требует, чтобы
# получатель был зарегистрирован, даже когда адрес групповой. Поэтому шлём
# каждой зарегистрированной рации лично — их в соте единицы.
#
# Позывной берётся из того же кэша, что и таблица в панели: у станции его нет,
# она знает только номера.

HOME_TEXT_MAX = 24          # больше на экран рации всё равно не влезает
HOME_PENDING = []           # что показать; наполняет разбор журнала


def build_home_display(text, pid=None, layout=None):
    """Строка на экран рации. Три раскладки, потому что механизмы разные:

      sdstl  протокол, тип SDS-TRANSFER, номер, кодировка, текст.
             Так шлёт FlowStation; годится для 0x82 и 0x89.
      raw    только байт протокола и сразу текст. Так делает библиотека
             tetra_pei для Motorola 0xDC (дежурный экран) — проверено, работает.
      simple протокол, кодировка, текст — форма «простых» сообщений стандарта
             без транспортного уровня: 0x02 (текст) и 0x09 (немедленный показ).

    Идентификаторы немедленного показа из таблицы 29.21 EN 300 392-2:
    0x09 без SDS-TL и 0x89 с SDS-TL. Рация показывает такой текст сразу,
    не складывая в папку входящих.
    """
    global _sds_mr
    pid = HOME_DISPLAY_PID if pid is None else pid
    layout = HOME_DISPLAY_LAYOUT if layout is None else layout
    text = text[:HOME_TEXT_MAX]
    if layout == "raw":
        # Legacy byte-oriented mode must not silently turn Cyrillic into '?'.
        try:
            body = text.encode("latin-1")
        except UnicodeEncodeError as error:
            raise ValueError("raw не передаёт кириллицу; выберите SDS-TL") from error
        return bytes([pid]) + body
    if layout == "simple":
        return bytes([pid]) + build_text_sdu(text)
    if layout != "sdstl":
        raise ValueError("неизвестный формат сообщения")
    _sds_mr = (_sds_mr + 1) % 256
    return bytes([pid, 0x00, _sds_mr]) + build_text_sdu(text)


_home_shown = ""            # что последний раз ушло на экраны
_home_until = 0.0           # до какого момента держать строку вещающего


async def home_display(text, hold=0.0, pid=None, layout=None, dest_ssi=None, source_ssi=None):
    """Разослать строку на экраны. Возвращает результат для панели."""
    global _home_shown, _home_until
    if not text:
        return {"ok": False, "error": "пустой текст"}
    if text == _home_shown and pid is None and layout is None and dest_ssi is None:
        return {"ok": True, "skipped": "то же самое уже передавалось БС", "delivery": "unconfirmed"}
    if dest_ssi is not None:
        try:
            dest_ssi = int(dest_ssi)
        except (TypeError, ValueError):
            return {"ok": False, "error": "неверный ISSI получателя"}
        if dest_ssi not in STATE.subscribers:
            return {"ok": False, "error": "выбранная рация не зарегистрирована"}
        dests = [dest_ssi]
        is_group = False
    elif HOME_DISPLAY_DEST:
        dests = [HOME_DISPLAY_DEST]          # широковещательно всем в соте
        is_group = True
    else:
        dests = [i for i in STATE.subscribers if i != SDS_SOURCE_ISSI]
        is_group = False
    if not dests:
        return {"ok": False, "error": "в соте нет зарегистрированных раций"}
    try:
        payload = build_home_display(text, pid, layout)
    except ValueError as error:
        return {"ok": False, "error": str(error)}
    for dest in dests:
        res = await send_sds_payload(dest, payload,
                                     dest_is_group=is_group, source_ssi=source_ssi)
        if not res["ok"]:
            STATE.event("error", f"строка на экран {dest} не ушла: {res['error']}",
                        "экран")
            return res
    _home_shown = text
    _home_until = now() + hold if hold else 0.0
    STATE.event("sds", f"на экраны раций: {text!r} "
                       f"(протокол {pid if pid is not None else HOME_DISPLAY_PID}, "
                       f"{layout or HOME_DISPLAY_LAYOUT})", "экран")
    return {"ok": True, "accepted": True, "delivery": "unconfirmed",
            "destinations": dests, "is_group": is_group,
            "pid": HOME_DISPLAY_PID if pid is None else pid,
            "layout": layout or HOME_DISPLAY_LAYOUT}


def home_display_for_call(call):
    """Текст про вещающего: позывной, если он известен, иначе только номер."""
    return HOME_DISPLAY_TEXT.format(issi=call["src"], group=call["dst"],
                                    call=callsign_of(call["src"]) or "").strip()


async def home_display_watcher():
    """Возвращает дежурный текст, когда разговор отпустил экран."""
    global _home_until
    if not HOME_DISPLAY:
        return
    while True:
        await asyncio.sleep(2)
        if _home_until and now() >= _home_until:
            _home_until = 0.0
            if HOME_DISPLAY_IDLE:
                await home_display(HOME_DISPLAY_IDLE)


# ---------------------------------------------------------------------------
# Температура Pluto
# ---------------------------------------------------------------------------

# Два независимых датчика, и мерят они разное:
#   AD9363 — сам радиотракт, греется от передачи;
#   XADC   — кристалл Zynq, греется от обработки и от корпуса в целом.
# Расходятся они обычно градусов на двадцать, и следить полезно за обоими:
# рост радиотракта при спокойном SoC означает проблему в передаче, а общий
# подъём — что коробке нечем дышать.

TEMPS = deque(maxlen=TEMP_POINTS)        # [{"ts":…, "rf":…, "soc":…}]
HOST_TEMPS = deque(maxlen=TEMP_POINTS)   # [{"ts":…, "cpu":…, "fan":…, "fan_max":…}]


def load_temps(path, dq):
    try:
        with open(path, encoding="utf-8") as f:
            for item in json.load(f)[-TEMP_POINTS:]:
                dq.append(item)
    except (OSError, ValueError):
        pass


def save_temps(path, dq):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(list(dq), f)
        os.replace(tmp, path)
    except OSError:
        pass  # график — украшение, из-за него ничего ломаться не должно


async def _iio(dev, chan):
    proc = await asyncio.create_subprocess_exec(
        "iio_attr", "-u", f"ip:{PLUTO_HOST}", "-c", dev, chan,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    vals = {}
    for line in out.decode("utf-8", "replace").splitlines():
        m = re.search(r"attr '(\w+)', value '([-\d.]+)'", line)
        if m:
            vals[m.group(1)] = float(m.group(2))
    return vals


async def read_pluto_temps():
    """AD9363 отдаёт милliградусы напрямую. XADC — сырой отсчёт, который надо
    пересчитать по своим же offset и scale: (raw + offset) * scale / 1000."""
    rf = soc = None
    try:
        v = await _iio("ad9361-phy", "temp0")
        if "input" in v:
            rf = round(v["input"] / 1000.0, 1)
    except Exception:
        pass
    try:
        v = await _iio("xadc", "temp0")
        if {"raw", "offset", "scale"} <= set(v):
            soc = round((v["raw"] + v["offset"]) * v["scale"] / 1000.0, 1)
    except Exception:
        pass
    return rf, soc


async def temp_poller():
    if not PLUTO_HOST:
        return
    while True:
        rf, soc = await read_pluto_temps()
        if rf is not None or soc is not None:
            TEMPS.append({"ts": now(), "rf": rf, "soc": soc})
            save_temps(TEMP_HISTORY, TEMPS)
            await broadcast()
        await asyncio.sleep(TEMP_INTERVAL)


# ---------------------------------------------------------------------------
# Температура машины, на которой работает станция
# ---------------------------------------------------------------------------
#
# На Raspberry Pi — датчик процессора и ступень вентилятора из термоподсистемы
# ядра. У виртуалки термозон нет: опрос тогда молча выключается, и плитка
# в панели не показывается.

THERMAL = "/sys/class/thermal"


def _read_sys(path):
    try:
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return None


def read_host_temp():
    """Температура процессора в °C и ступень вентилятора (текущая, наибольшая)."""
    cpu = fan = fan_max = None
    try:
        names = sorted(os.listdir(THERMAL))
    except OSError:
        return cpu, fan, fan_max
    for name in names:
        raw = _read_sys(f"{THERMAL}/{name}/temp") if name.startswith("thermal_zone") else None
        if raw and raw.lstrip("-").isdigit():
            cpu = round(int(raw) / 1000.0, 1)
            break
    for name in names:
        if name.startswith("cooling_device") and "fan" in (_read_sys(f"{THERMAL}/{name}/type") or ""):
            cur = _read_sys(f"{THERMAL}/{name}/cur_state")
            top = _read_sys(f"{THERMAL}/{name}/max_state")
            if cur and cur.isdigit() and top and top.isdigit():
                fan, fan_max = int(cur), int(top)
            break
    return cpu, fan, fan_max


async def host_temp_poller():
    if read_host_temp()[0] is None:
        return  # виртуалка: датчиков нет
    while True:
        cpu, fan, fan_max = read_host_temp()
        if cpu is not None:
            HOST_TEMPS.append({"ts": now(), "cpu": cpu, "fan": fan, "fan_max": fan_max})
            save_temps(HOST_TEMP_HISTORY, HOST_TEMPS)
            await broadcast()
        await asyncio.sleep(TEMP_INTERVAL)


# ---------------------------------------------------------------------------
# Позывные: разрешение ID через внешний справочник, с дисковым кэшем
# ---------------------------------------------------------------------------

# Кэш нужен не ради скорости, а ради приличия: справочник — чужой публичный
# сервис, и дёргать его на каждую перерисовку панели нельзя. Положительные
# записи живут вечно (позывной за ID закреплён), отрицательные перепроверяются
# через неделю — ID мог быть зарегистрирован уже после нашего запроса.
NEGATIVE_TTL = 7 * 24 * 3600

CALLSIGNS = {}          # issi -> {"call": str|None, "name": str, "city": str, "ts": float}
_resolving = set()      # чтобы не запрашивать один ID несколькими задачами сразу


def load_callsigns():
    try:
        with open(CALLSIGN_CACHE, encoding="utf-8") as f:
            data = json.load(f)
        return {int(k): v for k, v in data.items()}
    except (OSError, ValueError):
        return {}


def save_callsigns():
    """Пишем через временный файл: обрыв посреди записи не должен оставить
    покалеченный кэш, который потом не прочитается."""
    tmp = CALLSIGN_CACHE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in CALLSIGNS.items()}, f, ensure_ascii=False)
        os.replace(tmp, CALLSIGN_CACHE)
    except OSError as e:
        STATE.event("error", f"кэш позывных не сохранён: {e}", "сервис")


def callsign_of(issi):
    rec = CALLSIGNS.get(issi)
    return rec.get("call") if rec else None


def needs_lookup(issi):
    rec = CALLSIGNS.get(issi)
    if rec is None:
        return True
    if rec.get("call"):
        return False
    return now() - rec.get("ts", 0) > NEGATIVE_TTL


async def resolve_callsign(issi):
    if not CALLSIGN_URL or issi in _resolving or not needs_lookup(issi):
        return False
    _resolving.add(issi)
    try:
        url = CALLSIGN_URL.replace("{id}", str(issi))
        proc = await asyncio.create_subprocess_exec(
            "curl", "-s", "-m", "12", url,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        rec = {"call": None, "name": "", "city": "", "ts": now()}
        try:
            results = json.loads(out.decode("utf-8", "replace")).get("results") or []
            if results:
                r = results[0]
                rec = {"call": r.get("callsign") or None,
                       "name": (r.get("fname") or "").strip(),
                       "city": (r.get("city") or "").strip(),
                       "ts": now()}
        except ValueError:
            pass  # справочник ответил не JSON — считаем, что не нашли
        CALLSIGNS[issi] = rec
        save_callsigns()
        if rec["call"]:
            STATE.event("callsign", f"{issi} = {rec['call']}"
                        + (f", {rec['name']}" if rec["name"] else ""), "справочник")
        return True
    except Exception as e:
        STATE.event("error", f"справочник позывных: {e}", "сервис")
        return False
    finally:
        _resolving.discard(issi)


def known_issis():
    """Все ID, которые где-то показываются: абоненты и участники вызовов."""
    ids = set(STATE.subscribers)
    for c in STATE.calls:
        ids.add(c.get("src"))
    ids.add(SDS_SOURCE_ISSI)
    return {i for i in ids if isinstance(i, int) and i > 0}


async def callsign_resolver():
    """Фоновое разрешение. По одному запросу за раз и с паузой — чужой сервис
    не должен получать от нас очередь."""
    while True:
        changed = False
        for issi in sorted(known_issis()):
            if needs_lookup(issi):
                if await resolve_callsign(issi):
                    changed = True
                await asyncio.sleep(1)
        if changed:
            await broadcast()
        await asyncio.sleep(10)


async def reset_callsigns():
    CALLSIGNS.clear()
    try:
        os.unlink(CALLSIGN_CACHE)
    except FileNotFoundError:
        pass
    except OSError as e:
        return {"ok": False, "error": str(e)}
    STATE.event("callsign", "кэш позывных сброшен, справочник опрошу заново", "панель")
    await broadcast()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Журнал systemd как источник того, чего нет в телеметрии
# ---------------------------------------------------------------------------

RE_TX_LATE = re.compile(r"Too late to produce TX block")
RE_BACKHAUL = re.compile(r"backhaul (CONNECTED|DISCONNECTED)")
# «sent GROUP_TX» — отладочная строка о НАШЕЙ передаче в сеть; без исключения
# она превращалась бы в фантомный вызов «из сети».
RE_GROUP_TX = re.compile(r"(?<!sent )GROUP_TX uuid=(\S+?)\s+src=(\d+) dst=(\d+)")
RE_LOCAL_CALL = re.compile(
    r"forwarding local call to TetraPack: call_id=(\d+) src=(\d+) gssi=(\d+)")
RE_SUB_UPDATE = re.compile(
    r"MmSubscriberUpdate \{ issi: (\d+), groups: \[([^\]]*)\], action: (\w+)")
RE_CALL_ENDED = re.compile(
    r"group call ended uuid=(\S+) call_id=(?:Some\((\d+)\)|None) gssi=\d+ frames=(\d+)")
RE_LOCAL_STOP = re.compile(r"local call transmission stopped.*?uuid=(\S+) frames=(\d+)")
RE_JITTER = re.compile(
    r"high jitter on uuid=(\S+) target_frames=(\d+) queue=\d+ "
    r"underruns=(\d+) overflow_drops=(\d+) jitter_ms=([\d.]+)")


# ---------------------------------------------------------------------------
# Качество звука из сети по вызовам
# ---------------------------------------------------------------------------
#
# Станция не пишет статистику по каждой передаче, но прохождение звука
# видно по двум строкам журнала:
#
#   group call ended … call_id=Some(N) … frames=N — сколько речевых кадров
#       пришло. Счётчик живёт на канале, а не на передаче: при смене говорящего
#       в том же канале он продолжается (5495, затем 5541). Кадры конкретной
#       передачи — разность с прошлым значением того же call_id.
#
#   high jitter … underruns=N overflow_drops=N jitter_ms=X — буфер против
#       рывков сети. Пишется не чаще раза в 5 с и только когда что-то не так.
#       Провал (underrun) — буфер опустел, звук встаёт на время, пока он снова
#       наберёт несколько кадров, это около трети секунды. Выброшенные кадры
#       (overflow_drops) — буфер переполнился, кусок речи потерян.
#
# Замечено на живом трафике: один провал бывает почти в каждой передаче.
# Поэтому один — «жёлтый», а «красный» — от двух или при выброшенных кадрах.

JITTER_WARN_MS = 20.0       # около трети интервала кадра (56.7 мс)
CALL_FRAMES = {}            # call_id → (время, frames) последнего завершения


def call_quality(call):
    if call["dir"] != "из сети":
        return "sent" if call.get("end") else "live"
    if call.get("end") is None:
        return "live"
    if call.get("drops", 0) > 0 or call.get("underruns", 0) >= 2:
        return "bad"
    if (call.get("underruns", 0) == 1 or (call.get("jitter_ms") or 0) >= JITTER_WARN_MS
            or (call.get("target") or 0) >= 8):
        return "warn"
    return "ok"


def find_call(uuid):
    for call in STATE.calls:
        if call.get("uuid") == uuid:
            return call
    return None


def net_quality(window=3600):
    """Сводка по завершённым вызовам из сети за последний час."""
    edge = now() - window
    done = [c for c in STATE.calls
            if c["dir"] == "из сети" and c.get("end") and c["ts"] >= edge]
    return {
        "calls": len(done),
        "bad": sum(1 for c in done if c["q"] == "bad"),
        "warn": sum(1 for c in done if c["q"] == "warn"),
        "drops": sum(c.get("drops", 0) for c in done),
        "jitter_max": max((c.get("jitter_ms") or 0.0 for c in done), default=0.0),
    }


def parse_journal_line(line):
    line = ANSI.sub("", line).rstrip()

    # Пропуски передачи считаем, но событиями не засоряем: их бывают
    # десятки тысяч в минуту, и каждый по отдельности ничего не значит.
    if RE_TX_LATE.search(line):
        TX_MISSES.append(now())
        return None

    m = RE_BACKHAUL.search(line)
    if m:
        STATE.backhaul = "подключён" if m.group(1) == "CONNECTED" else "разорван"
        return STATE.event("backhaul", f"Brew: {STATE.backhaul}", "журнал")

    m = RE_GROUP_TX.search(line)
    if m:
        call = {"ts": now(), "dir": "из сети", "uuid": m.group(1),
                "src": int(m.group(2)), "dst": int(m.group(3)),
                "end": None, "frames": None, "q": "live"}
        STATE.calls.appendleft(call)
        if HOME_DISPLAY:
            # Отправку делает journal_reader: здесь мы не в асинхронном контексте
            HOME_PENDING.append(home_display_for_call(call))
        return STATE.event(
            "call", f"вызов из сети: {call['src']} -> группа {call['dst']}", "журнал")

    m = RE_LOCAL_CALL.search(line)
    if m:
        call = {"ts": now(), "dir": "в сеть", "uuid": None,
                "src": int(m.group(2)), "dst": int(m.group(3)),
                "end": None, "frames": None, "q": "live"}
        STATE.calls.appendleft(call)
        return STATE.event(
            "call", f"вызов в сеть: {call['src']} -> группа {call['dst']}", "журнал")

    m = RE_JITTER.search(line)
    if m:
        call = find_call(m.group(1))
        if not call:
            return None
        call["target"] = max(call.get("target") or 0, int(m.group(2)))
        call["underruns"] = max(call.get("underruns", 0), int(m.group(3)))
        call["drops"] = max(call.get("drops", 0), int(m.group(4)))
        call["jitter_ms"] = max(call.get("jitter_ms") or 0.0, float(m.group(5)))
        if call.get("end"):
            call["q"] = call_quality(call)
        return call

    m = RE_CALL_ENDED.search(line)
    if m:
        call = find_call(m.group(1))
        if not call:
            return None
        t, frames = now(), int(m.group(3))
        if m.group(2) is not None:
            cid = int(m.group(2))
            prev = CALL_FRAMES.get(cid)
            # Тот же канал продолжился после смены говорящего — вычитаем прошлое
            if prev and t - prev[0] < 120 and frames >= prev[1]:
                CALL_FRAMES[cid] = (t, frames)
                frames -= prev[1]
            else:
                CALL_FRAMES[cid] = (t, frames)
        call["end"], call["frames"] = t, frames
        call["q"] = call_quality(call)
        if call["q"] == "bad":
            return STATE.event(
                "call", f"звук из сети рвался: {call['src']} -> группа {call['dst']}, "
                        f"провалов {call.get('underruns', 0)}, "
                        f"выброшено кадров {call.get('drops', 0)}", "журнал")
        return call

    m = RE_LOCAL_STOP.search(line)
    if m:
        # В строке начала нашей передачи нет uuid — сопоставляем с последней открытой
        for call in STATE.calls:
            if call["dir"] == "в сеть" and call.get("end") is None:
                call.update(uuid=m.group(1), end=now(), frames=int(m.group(2)))
                call["q"] = call_quality(call)
                return call
        return None

    m = RE_SUB_UPDATE.search(line)
    if m:
        return STATE.event(
            "mm", f"MM: {m.group(3)} issi={m.group(1)} группы=[{m.group(2)}]", "журнал")

    return None


RE_AFFIL = re.compile(r"issi=(\d+)\s*→\s*(DE)?AFFILIATE groups=\[([0-9,\s]*)\]")
RE_MM_UPD = re.compile(
    r"MmSubscriberUpdate \{ issi: (\d+), groups: \[([0-9,\s]*)\], action: (\w+)")


def _groups(text):
    return [int(x) for x in text.replace(" ", "").split(",") if x]


async def station_started_at():
    """Момент запуска станции. Всё, что в журнале раньше, относится
    к прошлой её жизни и к текущему составу абонентов отношения не имеет.
    ExecMainStartTimestamp включает регистрации во время ExecStartPost:
    ActiveEnterTimestamp наступает только после завершения этого шага."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "show", STATION_UNIT, "-p", "ExecMainStartTimestamp", "--value",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return out.decode().strip()
    except Exception:
        return ""


async def resync_subscribers():
    """Перечитывает состав раций из журнала станции.

    Нужно потому, что телеметрия событийная: станция сообщает о регистрации
    один раз и больше не повторяет. Если панель перезапустилась позже рации,
    она о ней никогда не узнает — и показывает пустую соту при работающей связи.
    Проверять состав можно только пересказом журнала с момента старта станции.
    """
    since = await station_started_at()
    if not since:
        return
    unit = STATION_UNIT.removesuffix(".service")
    try:
        proc = await asyncio.create_subprocess_exec(
            "journalctl", "-u", unit, "--since", since, "--no-pager", "-o", "cat",
            "--grep", "AFFILIATE|MmSubscriberUpdate",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
    except Exception as e:
        STATE.event("error", f"пересказ журнала не удался: {e}", "сервис")
        return

    subs = {}
    for raw in out.decode("utf-8", "replace").splitlines():
        line = ANSI.sub("", raw)

        m = RE_MM_UPD.search(line)
        if m:
            issi, groups, action = int(m.group(1)), _groups(m.group(2)), m.group(3)
            if action.lower().startswith("dereg"):
                subs.pop(issi, None)
            else:
                sub = subs.setdefault(issi, {"groups": [], "since": now(), "last_seen": now()})
                for g in groups:
                    if g not in sub["groups"]:
                        sub["groups"].append(g)
            continue

        m = RE_AFFIL.search(line)
        if m:
            issi, off, groups = int(m.group(1)), bool(m.group(2)), _groups(m.group(3))
            sub = subs.setdefault(issi, {"groups": [], "since": now(), "last_seen": now()})
            if off:
                sub["groups"] = [g for g in sub["groups"] if g not in groups]
            else:
                for g in groups:
                    if g not in sub["groups"]:
                        sub["groups"].append(g)

    if subs != STATE.subscribers:
        STATE.subscribers = subs
        names = ", ".join(str(i) for i in sorted(subs)) or "никого"
        STATE.event("resync", f"состав раций восстановлен из журнала: {names}", "сервис")
        await broadcast()


TX_MISSES = deque(maxlen=100000)   # отметки времени пропусков передачи
_last_watchdog_restart = 0.0


def tx_miss_rate(window=60):
    """Сколько пропусков передачи за последние `window` секунд."""
    edge = now() - window
    while TX_MISSES and TX_MISSES[0] < edge:
        TX_MISSES.popleft()
    return len(TX_MISSES)


async def tx_watchdog():
    """Перезапускает станцию, если она свалилась в шторм пропусков передачи.

    Из этого состояния станция сама не выходит: она не падает, а бесконечно
    догоняет упущенные дедлайны, поэтому Restart=always в юните не срабатывает.
    Снаружи это выглядит как исправная станция, которая молчит в эфир, —
    рация показывает отсутствие сети.

    Причина запускается всплеском потерь сэмплов от Pluto: временная база
    сбивается, и вернуть её умеет только перезапуск, при котором заново
    поднимается и гаджет на Pluto.
    """
    global _last_watchdog_restart
    if not TX_WATCHDOG_MISSES:
        return
    while True:
        await asyncio.sleep(15)
        rate = tx_miss_rate()
        if rate < TX_WATCHDOG_MISSES:
            continue
        if STATE.station != "active" or not STATE.station_wanted:
            continue  # оператор сам остановил — не лезем
        # Подъём станции сам по себе даёт десятки тысяч пропусков, пока
        # не установится поток от Pluto. Без этой проверки сторож принял бы
        # штатный старт за аварию и устроил бы цикл перезапусков.
        if now() - STATE.station_since < STARTUP_GRACE:
            TX_MISSES.clear()
            continue
        if now() - _last_watchdog_restart < TX_WATCHDOG_COOLDOWN:
            continue  # только что перезапускали, даём прийти в себя
        _last_watchdog_restart = now()
        TX_MISSES.clear()
        STATE.event("error", f"шторм пропусков передачи ({rate} за минуту), "
                             f"перезапускаю станцию", "сторож")
        await notify(f"станция перестала передавать ({rate} пропусков за минуту), "
                     f"перезапускаю")
        await broadcast()
        ok, err = await systemctl("restart")
        if not ok:
            STATE.event("error", f"сторож не смог перезапустить: {err}", "сторож")


async def journal_reader():
    unit = STATION_UNIT.removesuffix(".service")
    while True:
        try:
            proc = await asyncio.create_subprocess_exec(
                "journalctl", "-u", unit, "-f", "-n", "0", "-o", "cat",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            async for raw in proc.stdout:
                if parse_journal_line(raw.decode("utf-8", "replace")):
                    await broadcast()
                if HOME_PENDING:
                    # Показываем только последнее: пока шлём одну строку,
                    # говорящий мог успеть смениться
                    text = HOME_PENDING[-1]
                    HOME_PENDING.clear()
                    await home_display(text, hold=HOME_DISPLAY_HOLD)
        except Exception as e:
            STATE.event("error", f"чтение журнала: {e}", "сервис")
        await asyncio.sleep(5)


# ---------------------------------------------------------------------------
# Браузер: аутентификация и обработка
# ---------------------------------------------------------------------------

def check_basic(headers):
    header = headers.get("Authorization", "")
    if not header.startswith("Basic "):
        return False
    try:
        user, _, password = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except Exception:
        return False
    # Сравнение постоянного времени: пароль короткий, утечка по таймингу реальна.
    # Сравниваем байты, а не строки: compare_digest падает на не-ASCII строках,
    # и логин, набранный в русской раскладке, ронял обработчик — браузер вместо
    # «неверный пароль» получал «Failed to open a WebSocket connection».
    return (hmac.compare_digest(user.encode("utf-8"), DASH_USER.encode("utf-8"))
            and hmac.compare_digest(password.encode("utf-8"), DASH_PASSWORD.encode("utf-8")))


def check_cookie(headers):
    for raw in headers.get_all("Cookie"):
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "dash" and hmac.compare_digest(value.encode("utf-8"),
                                                      SESSION_TOKEN.encode("utf-8")):
                return True
    return False


def authorized(headers):
    if not AUTH_REQUIRED:
        return True
    return check_basic(headers) or check_cookie(headers)


def unauthorized():
    body = "Требуется вход\n".encode("utf-8")
    headers = Headers()
    headers["WWW-Authenticate"] = 'Basic realm="tetra-dash"'
    headers["Content-Type"] = "text/plain; charset=utf-8"
    headers["Content-Length"] = str(len(body))
    return Response(401, "Unauthorized", headers, body)


def decode_radio_channels(records):
    """Replay physical call allocation, including the post-PTT hangtime.

    Journal ordering can differ from event ordering; use monotonic timestamps.
    A Brew speaker ending is not a D-RELEASE and must not mark the radio idle.
    """
    active, last_release = {}, 0.0
    for item in sorted(records, key=lambda r: int(r.get("__MONOTONIC_TIMESTAMP", 0))):
        message = item.get("MESSAGE", "")
        if isinstance(message, list):
            message = bytes(message).decode("utf-8", "replace")
        message = ANSI.sub("", message)
        setup = re.search(r"sending D-SETUP for NEW call call_id=(\d+) gssi=(\d+)", message)
        release = re.search(r"-> DRelease \{ call_identifier: (\d+)", message)
        if setup:
            active[int(setup[1])] = int(setup[2])
        if release:
            active.pop(int(release[1]), None)
            last_release = int(item["__MONOTONIC_TIMESTAMP"]) / 1_000_000
    return active, last_release


async def read_radio_channels(since):
    proc = await asyncio.create_subprocess_exec(
        "journalctl", "-b", "-u", STATION_UNIT, "--since", since,
        "--no-pager", "-o", "json", "--grep", "sending D-SETUP for NEW|-> DRelease",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    # journalctl exits 1 when no entries matched; an empty current session is idle.
    if proc.returncode not in (0, 1):
        raise RuntimeError("не удалось прочитать состояние голосового канала")
    records = [json.loads(line) for line in out.decode("utf-8").splitlines() if line.strip()]
    return decode_radio_channels(records)


async def wait_for_radio_idle(dest_ssi, timeout=120):
    since = await station_started_at()
    if not since:
        return {"ok": False, "error": "не удалось определить текущий запуск БС"}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        active, last_release = await read_radio_channels(since)
        targets = STATE.subscribers.values() if dest_ssi is None else [STATE.subscribers.get(dest_ssi, {})]
        groups = {group for radio in targets for group in radio.get("groups", [])}
        busy = any(group in groups for group in active.values())
        if not busy and time.monotonic() - last_release >= 0.2:
            return {"ok": True}
        await asyncio.sleep(0.25)
    return {"ok": False, "error": "голосовой канал занят более двух минут; сообщение не отправлено"}


async def handle_text_request(ws, req):
    """Queue user messages while the radio is on a traffic channel.

    The production BS sends these SDS on MCCH, not FACCH. Keep processing other
    browser commands while this task waits. Closing the browser cancels the wait.
    """
    kind = "sds_result" if req["cmd"] == "send_sds" else "home_display_result"
    try:
        dest = int(req["dest"]) if req.get("dest") is not None else None
        if req["cmd"] == "send_sds" and dest is None:
            raise ValueError("выберите получателя")
        await ws.send(json.dumps({"type": "message_waiting", "for_type": kind,
                                  "text": "Ожидаю свободный радиоканал (до 2 минут). Пакет ещё не передан БС."}, ensure_ascii=False))
        readiness = await wait_for_radio_idle(dest)
        if not readiness["ok"]:
            result = readiness
        elif req["cmd"] == "send_sds":
            result = await send_sds(dest, req["text"], bool(req.get("is_group", False)), source_ssi=req.get("source"))
        else:
            result = await home_display(str(req.get("text", ""))[:HOME_TEXT_MAX], hold=HOME_DISPLAY_HOLD,
                                        pid=req.get("pid"), layout=req.get("layout"), dest_ssi=dest,
                                        source_ssi=req.get("source"))
        await ws.send(json.dumps({"type": kind, **result}, ensure_ascii=False))
    except asyncio.CancelledError:
        raise
    except Exception as error:
        try:
            await ws.send(json.dumps({"type": kind, "ok": False, "error": str(error)}, ensure_ascii=False))
        except Exception:
            pass


async def browser_handler(ws):
    STATE.browsers.add(ws)
    message_tasks = {}

    def finished(kind, task):
        if message_tasks.get(kind) is task:
            message_tasks.pop(kind, None)
        if not task.cancelled():
            task.exception()  # retrieve exceptions if the connection disappeared

    try:
        await ws.send(json.dumps(snapshot(), ensure_ascii=False))
        async for message in ws:
            try:
                req = json.loads(message)
            except Exception:
                continue

            cmd = req.get("cmd")
            if cmd in ("send_sds", "home_display"):
                previous = message_tasks.get(cmd)
                if previous is None or previous.done():
                    task = asyncio.create_task(handle_text_request(ws, req))
                    message_tasks[cmd] = task
                    task.add_done_callback(lambda task, kind=cmd: finished(kind, task))
            elif cmd == "reset_callsigns":
                result = await reset_callsigns()
                await ws.send(json.dumps({"type": "callsign_result", **result},
                                         ensure_ascii=False))
            elif cmd == "station":
                result = await station_control(req.get("action"))
                await ws.send(json.dumps({"type": "station_result", **result},
                                         ensure_ascii=False))
            elif cmd == "talker_name":
                result = await set_talker_name(
                    int(req.get("issi", 0)),
                    str(req.get("name", ""))[:TALKER_NAME_MAX])
                await ws.send(json.dumps({"type": "talker_name_result", **result},
                                         ensure_ascii=False))
            elif cmd == "power" and req.get("action") == "off":
                result = await power_off()
                await ws.send(json.dumps({"type": "power_result", **result},
                                         ensure_ascii=False))
            await broadcast()
    finally:
        tasks = list(message_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        STATE.browsers.discard(ws)


def http_page(connection, request):
    """Аутентификация проверяется здесь для всех запросов, включая рукопожатие
    WebSocket, — так проверка ровно одна и обойти её нечем."""
    if not authorized(request.headers):
        return unauthorized()

    if request.path == "/ws":
        return None  # пропускаем в обработчик WebSocket

    path = request.path.partition("?")[0]
    asset = ASSETS.get(path)
    if asset is None:
        body = b"Not found"
        return Response(404, "Not Found", Headers([
            ("Content-Type", "text/plain; charset=utf-8"),
            ("Content-Length", str(len(body))),
        ]), body)
    asset_path, content_type = asset
    try:
        with open(asset_path, "rb") as f:
            body = f.read()
    except OSError as e:
        body = f"Ресурс панели не читается: {e}".encode("utf-8")
        headers = Headers()
        headers["Content-Type"] = "text/plain; charset=utf-8"
        headers["Content-Length"] = str(len(body))
        return Response(500, "Internal Server Error", headers, body)

    headers = Headers()
    headers["Content-Type"] = content_type
    headers["Content-Length"] = str(len(body))
    headers["Cache-Control"] = "no-store"
    headers["X-Content-Type-Options"] = "nosniff"
    if AUTH_REQUIRED and path in ("/", "/index.html"):
        # JS не умеет добавлять заголовки к WebSocket, а печенье к своему же
        # origin браузер отправляет сам — этим и авторизуем /ws
        headers["Set-Cookie"] = (
            f"dash={SESSION_TOKEN}; Path=/; SameSite=Strict; HttpOnly")
    return Response(200, "OK", headers, body)


# ---------------------------------------------------------------------------

async def main():
    if AUTH_REQUIRED:
        auth_note = f"вход {DASH_USER}"
    elif DASH_BIND in ("127.0.0.1", "localhost", "::1"):
        auth_note = "без пароля, только петля"
    else:
        auth_note = "ВНИМАНИЕ: без пароля и слушает сеть"

    async with (
        serve(telemetry_handler, "127.0.0.1", TELEMETRY_PORT,
              subprotocols=[TELEMETRY_PROTOCOL]),
        serve(control_handler, "127.0.0.1", CONTROL_PORT,
              subprotocols=[CONTROL_PROTOCOL]),
        serve(browser_handler, DASH_BIND, HTTP_PORT, process_request=http_page),
    ):
        print(f"tetra-dash: телеметрия :{TELEMETRY_PORT}, управление :{CONTROL_PORT}, "
              f"панель {DASH_BIND}:{HTTP_PORT} ({auth_note})", flush=True)
        load_temps(TEMP_HISTORY, TEMPS)
        load_temps(HOST_TEMP_HISTORY, HOST_TEMPS)
        CALLSIGNS.update(load_callsigns())
        if CALLSIGNS:
            STATE.event("callsign", f"кэш позывных: {len(CALLSIGNS)} записей", "сервис")
        STATE.event("link", "сервис запущен", "сервис")
        await resync_subscribers()
        await asyncio.gather(journal_reader(), station_watcher(),
                             callsign_resolver(), temp_poller(), host_temp_poller(),
                             home_display_watcher(), talker_names_sync(),
                             tx_watchdog(), system_poller())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
