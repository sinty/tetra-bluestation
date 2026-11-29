"""Run on the BS via stdin; exact query only, with fail-closed isolation checks."""
import ast
import asyncio
import base64
import datetime
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import time
import tomllib

from websockets.asyncio.client import connect

ROOT = Path('/home/claude/tetra-callsign-lab/20261128-01a220e2')
PAYLOAD = bytes.fromhex('e000010141542b4d43444e544e3d3f0d')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def config(path):
    result = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            parts = shlex.split(value, comments=True)
            result[key.strip()] = parts[0] if parts else ''
    return result


def firewall_form(text):
    text = re.sub(r'counter packets \d+ bytes \d+', 'counter', text)
    return re.sub(r'\s+', '', text)


def preflight():
    guard = ROOT / 'guard.nft'
    require(hashlib.sha256(guard.read_bytes()).hexdigest() ==
            'c1f4dba8e95647f114b060f3322e6431869ad56fa96bc7acbd0958a75f9ffe58',
            'Unexpected firewall template')
    actual = run('/usr/sbin/nft', 'list', 'table', 'inet', 'codex_callsign_lab')
    require(firewall_form(actual) == firewall_form(guard.read_text()),
            'Firewall rules differ from reviewed local-only policy')
    require('brew' not in tomllib.loads((ROOT / 'offline.toml').read_text()),
            'Brew must be absent')
    pid = int(run('systemctl', 'show', 'bluestation-bs.service', '-p', 'MainPID', '--value'))
    cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
    require(str(ROOT / 'offline.toml').encode() in cmdline, 'BS is not using offline.toml')
    require(hashlib.sha256(Path(f'/proc/{pid}/exe').read_bytes()).hexdigest() ==
            '639df928eb04d3ef26905b618e38b8767917613d3a746e760e5c7587731d661b',
            'Unexpected BS binary')
    dashboard_pid = int(run('systemctl', 'show', 'tetra-dash.service', '-p', 'MainPID', '--value'))
    environ = Path(f'/proc/{dashboard_pid}/environ').read_bytes().split(b'\0')
    require(('TETRA_LAB_CONF=' + str(ROOT / 'dashboard.conf')).encode() in environ,
            'Dashboard is not using isolated configuration')
    conf = config(ROOT / 'dashboard.conf')
    require(conf.get('HOME_DISPLAY') == '0' and conf.get('TALKER_NAMES') == '0',
            'Automatic display/name transmission must be disabled')
    require(conf.get('HOME_DISPLAY_DEST') == '0' and conf.get('SDS_SOURCE_ISSI') == '2501206',
            'Unexpected SDS addressing')
    # Execute only the pure packet builder, without importing the dashboard service.
    source = Path('/home/claude/tetra-dash/tetra_dash.py').read_text()
    builder = next(n for n in ast.parse(source).body
                   if isinstance(n, ast.FunctionDef) and n.name == 'build_home_display')
    namespace = {'HOME_TEXT_MAX': 140}
    exec(compile(ast.Module(body=[builder], type_ignores=[]), '<packet-builder>', 'exec'), namespace)
    body = PAYLOAD[1:].decode('latin-1')
    require(namespace['build_home_display'](body, pid=224, layout='raw') == PAYLOAD,
            'Existing dashboard would alter the packet')
    return conf, actual


def decode_incoming(journal):
    """Decode logged uplink SDS user data, retaining source confirmation nearby."""
    lines = journal.splitlines()
    received = []
    for index, line in enumerate(lines):
        if '<- USdsData {' not in line:
            continue
        match = re.search(r'Type4\((\d+), (\[[\d, ]*\])\)', line)
        if not match:
            continue
        payload = bytes(json.loads(match[2]))
        item = {'len_bits': int(match[1]), 'payload_hex': payload.hex()}
        following = '\n'.join(lines[index + 1:index + 5])
        addresses = re.search(r'U-SDS-DATA from ISSI (\d+) to ISSI (\d+)', following)
        if addresses:
            item.update(source=int(addresses[1]), dest=int(addresses[2]))
        if len(payload) >= 4 and payload[1] >> 4 == 1:
            item.update(sds_tl_type='SDS-REPORT', pid=payload[0],
                        delivery_status=payload[2], message_reference=payload[3])
            item['matches_query'] = (payload[0] == PAYLOAD[0] and payload[3] == PAYLOAD[2]
                                     and item.get('source') == 2503492 and item.get('dest') == 2501206)
            if payload[2] == 0x50:
                item['delivery_status_meaning'] = 'Protocol not supported'
        received.append(item)
    return received


async def main():
    conf, firewall = preflight()
    auth = 'Basic ' + base64.b64encode(
        (conf['DASH_USER'] + ':' + conf['DASH_PASSWORD']).encode()).decode()
    async with connect('ws://127.0.0.1:' + conf.get('DASH_HTTP_PORT', '8088') + '/ws',
                       additional_headers={'Authorization': auth}) as ws:
        snapshot = json.loads(await asyncio.wait_for(ws.recv(), 10))
        require(snapshot.get('control_link') and snapshot.get('telemetry_link') and
                snapshot.get('station') == 'active', 'BS links are not ready')
        require(snapshot.get('sds_source') == 2501206, 'Unexpected live SDS source')
        subscribers = [s['issi'] for s in snapshot.get('subscribers', [])]
        require(set(subscribers) == {2501206, 2503492},
                'Both lab radios must be registered, with no additional recipients')
        # Re-check immediately before dispatch; the client sends exactly once.
        preflight()
        start = time.time()
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        prefix = ROOT / ('rcsds-query-' + stamp)
        plan = {'at': 'AT+MCDNTN=?', 'source': 2501206, 'dest': 2503492,
                'payload_hex': PAYLOAD.hex(), 'len_bits': len(PAYLOAD) * 8,
                'sent_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                'subscribers': subscribers, 'firewall_before': firewall,
                'radio_configuration': 'unknown; operator does not recall changes'}
        prefix.with_suffix('.planned.json').write_text(json.dumps(plan, indent=2))
        await ws.send(json.dumps({'cmd': 'home_display', 'pid': 224, 'layout': 'raw',
                                 'text': PAYLOAD[1:].decode('latin-1')}))
        result = None
        deadline = time.monotonic() + 15
        while result is None:
            message = json.loads(await asyncio.wait_for(ws.recv(), max(.01, deadline-time.monotonic())))
            if message.get('type') == 'home_display_result':
                result = message
        await asyncio.sleep(20)
    journal = run('journalctl', '-u', 'bluestation-bs.service', '--since', '@' + str(int(start)),
                  '--no-pager', '-o', 'short-iso-precise')
    prefix.with_suffix('.log').write_text(journal)
    relevant = [line for line in journal.splitlines()
                if any(token in line for token in ('SDS', 'SdsData', 'Type4(', 'received ACK'))]
    report = {**plan, 'control_result': result, 'observation_seconds': time.time()-start,
              'received_sdus': decode_incoming(journal),
              'relevant_journal': relevant, 'journal_path': str(prefix.with_suffix('.log')),
              'interpretation': 'Control success/LLC ACK is not an AT reply or proof of UI support.'}
    prefix.with_suffix('.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps({**report, 'result_path': str(prefix.with_suffix('.json'))},
                     ensure_ascii=False, indent=2), flush=True)
    require(result.get('ok'), 'BS rejected query; inspect saved report')


if __name__ == '__main__':
    asyncio.run(main())
