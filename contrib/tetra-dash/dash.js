"use strict";
const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const demo = new URLSearchParams(location.search).get("demo") === "1";
let ws, state = null, connected = false, receivedAt = 0, sourceFilter = "all";
const pending = new Set();
const resultTypes = {sds_result:"sds-result", callsign_result:"cfg-result", power_result:"ctl-result", station_result:"ctl-result", home_display_result:"hmd-result"};
const storage = {
  get(key, fallback) { try { return localStorage.getItem("tetra-" + key) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem("tetra-" + key, value); } catch { /* Storage can be disabled. */ } }
};
function hhmmss(ts) { return new Date(ts * 1000).toLocaleTimeString("ru-RU", {hour12:false}); }
function stamp(ts) { return new Date(ts * 1000).toLocaleString("ru-RU", {day:"2-digit", month:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit"}); }
function since(ts) {
  if (!ts) return "—";
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  return s < 60 ? s + " с" : s < 3600 ? Math.floor(s / 60) + " мин" : Math.floor(s / 3600) + " ч " + Math.floor(s % 3600 / 60) + " мин";
}
function fmtDur(sec) { const s = Math.max(0, Math.round(sec)); return s < 60 ? s + " с" : Math.floor(s / 60) + ":" + String(s % 60).padStart(2,"0"); }
function uptime(sec) {
  if (sec == null) return "—";
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  return d ? `${d} д ${h} ч` : h ? `${h} ч ${m} мин` : `${m} мин`;
}
function size(bytes) { return bytes == null ? "—" : bytes >= 1073741824 ? (bytes / 1073741824).toFixed(1) + " ГБ" : Math.round(bytes / 1048576) + " МБ"; }
function dot(id, status) { $(id).className = "dot " + (status == null ? "" : status ? "on" : "off"); }
function stationWords(s) {
  if (s.station_busy) return {text:s.station_busy, cls:"busy"};
  if (s.station === "active") return {text:"Работает", cls:"on"};
  if (s.station === "failed") return {text:"Авария", cls:"off"};
  if (s.station === "activating") return {text:"Запускается", cls:"busy"};
  if (s.station === "неизвестно" || s.station === "unknown") return {text:"Нет данных", cls:""};
  if (!s.station_wanted) return {text:"Остановлена", cls:""};
  return {text:"Не работает", cls:"off"};
}
function callName(c) { return state?.callsigns?.[c.src] || String(c.src); }
function isLive(c) { return connected && state?.station === "active" && !c.end && Date.now() / 1000 - c.ts < 600; }
function qualityTitle(c) {
  if (!c.end) return "";
  const parts = [`Кадров: ${c.frames ?? "?"}`];
  if (c.dir === "из сети") {
    parts.push(`Провалов: ${c.underruns || 0}`, `Выброшено: ${c.drops || 0}`);
    if (c.jitter_ms != null) parts.push(`Джиттер: ${Number(c.jitter_ms).toFixed(1)} мс`);
    if (c.target) parts.push(`Буфер: ${c.target} кадров`);
  }
  return parts.join(" · ");
}
function qualityCell(c) {
  if (!c.end) return isLive(c) ? '<span class="ok">В эфире</span>' : '<span class="dim">Нет данных</span>';
  if (c.q === "sent") return `<span class="dim">${esc(c.frames ?? "?")} кадров</span>`;
  if (!["ok","warn","bad"].includes(c.q)) return '<span class="dim">Нет данных</span>';
  const jit = c.jitter_ms != null ? ` · ${Number(c.jitter_ms).toFixed(0)} мс` : "";
  const text = c.q === "ok" ? "Чисто" + jit : c.q === "warn" ? (c.underruns === 1 ? "1 провал" : "Буфер рос") + jit
    : c.drops ? `Потеряно ${c.drops} кадров` : `${c.underruns || 0} провалов${jit}`;
  return `<span class="dot qdot ${{ok:"on",warn:"warn",bad:"off"}[c.q]}"></span>${esc(text)}`;
}
function setConnection(on) {
  connected = on;
  dot("d-ws", on);
  dot("activity-dot", on);
  $("connection-text").textContent = on ? demo ? "Деморежим" : "На связи" : "Нет связи";
  $("activity-label").textContent = on ? demo ? "Демо" : "Обновляется" : "Нет связи";
  $("stale-banner").hidden = on || !state;
  updateControls();
  if (state) { drawCaller(); renderCalls(); renderSubscribers(); }
}
function updateControls() {
  const enabled = connected && !!state && !demo;
  $("b-start").disabled = !enabled || pending.has("station_result") || !!state.station_busy || state.station === "active";
  $("b-stop").disabled = !enabled || pending.has("station_result") || !!state.station_busy || state.station !== "active";
  $("b-power").disabled = !enabled || pending.has("power_result") || !!state.station_busy;
  $("b-reset-calls").disabled = !enabled || pending.has("callsign_result");
  $("hmd-send").disabled = !enabled || pending.has("home_display_result") || !state.control_link || !$("hmd-source").value || !$("hmd-dest").value || !$("hmd-text").value.trim();
  $("send").disabled = !enabled || pending.has("sds_result") || !state.control_link || !$("dest").value || !$("text").value.trim();
  $("text").disabled = pending.has("sds_result");
  $("dest").disabled = pending.has("sds_result");
  $("source").disabled = pending.has("sds_result");
  $("src").textContent = $("source").value || state?.sds_source || "—";
  const same = !!$("dest").value && $("dest").value === $("source").value;
  $("sds-address-note").hidden = !same;
  $("sds-address-note").textContent = "Отправитель совпадает с получателем. Для проверки выберите другую зарегистрированную рацию в поле отправителя.";
}
function render(s) {
  state = s;
  receivedAt = Date.now();
  $("dl").textContent = $("dl2").textContent = s.dl_freq ?? "—";
  $("ul").textContent = s.ul_freq ?? "—";
  $("host-name").textContent = s.host_name || "BlueStation";
  $("src").textContent = s.sds_source ?? "—";
  $("cache-info").textContent = `${s.callsign_cache ?? 0} записей в кэше`;
  const st = stationWords(s);
  $("t-st").textContent = st.text;
  $("t-st").className = "state " + st.cls;
  $("d-st").className = "dot " + st.cls;
  $("heading-state").textContent = st.text;
  for (const [id, key] of [["tel","telemetry_link"],["ctl","control_link"]]) {
    dot("d-" + id, s[key]);
    $("t-" + id).textContent = s[key] ? "На связи" : "Нет связи";
  }
  dot("d-bh", s.backhaul === "подключён");
  $("t-bh").textContent = s.backhaul || "Нет данных";
  const miss = s.tx_misses;
  const txKnown = s.station === "active" && miss != null;
  $("t-tx").textContent = !txKnown ? "Нет передачи" : miss ? miss + " пропусков/мин" : "Без пропусков";
  $("d-tx").className = "dot " + (!txKnown ? "" : miss === 0 ? "on" : miss < 100 ? "busy" : "off");
  const groups = [...new Set((s.subscribers || []).flatMap(r => r.groups || []))].sort((a,b) => a-b);
  $("group-count").textContent = groups.length;
  $("groups").innerHTML = groups.length ? groups.map(g => `<span class="group-tag"><small>TG</small>${esc(g)}</span>`).join("") : '<span class="empty">Нет данных о группах</span>';
  const signature = JSON.stringify((s.subscribers || []).map(r => [r.issi,r.call]));
  for (const id of ["dest","hmd-dest"]) if ($(id).dataset.signature !== signature) {
    const prev = $(id).value;
    $(id).replaceChildren(new Option("Выберите рацию", ""), ...(s.subscribers || []).map(r => new Option(r.call ? `${r.call} · ${r.issi}` : r.issi, r.issi)));
    $(id).value = prev;
    $(id).dataset.signature = signature;
  }
  const senders = new Map((s.subscribers || []).map(r => [r.issi, r.call ? `${r.call} · ${r.issi}` : String(r.issi)]));
  if (s.sds_source != null && !senders.has(s.sds_source)) senders.set(s.sds_source, `Панель · ${s.sds_source}`);
  const senderSignature = JSON.stringify([...senders]);
  for (const id of ["source","hmd-source"]) if ($(id).dataset.signature !== senderSignature) {
    const prev = $(id).value;
    $(id).replaceChildren(...[...senders].map(([value,label])=>new Option(label,value)));
    $(id).value = senders.has(Number(prev)) ? prev : String(s.sds_source ?? "");
    $(id).dataset.signature = senderSignature;
  }
  const hmd=s.home_display;
  $("hmd-config-note").textContent = hmd ? `Фоновая строка: ${hmd.automatic ? "включена" : "выключена"}; формат ${hmd.layout}, адрес ${hmd.dest === 16777215 ? "broadcast" : hmd.dest || "зарегистрированные рации"}. Она работает независимо от ручной формы.` : "Настройки фоновой строки не получены.";
  drawMetrics();
  drawCaller();
  renderCalls();
  renderSubscribers();
  drawNet();
  drawTemps();
  renderLogs();
  updateControls();
  $("last-update").textContent = `Обновлено ${hhmmss(Date.now() / 1000)}${demo ? " · демонстрационные данные" : ""}`;
}
function drawMetrics() {
  const m = state.system || {}, host = state.host_now || {}, pluto = state.temp_now || {};
  function percent(id, value) {
    $(id).innerHTML = value == null ? "—" : Number(value).toFixed(0) + "<small>%</small>";
    $(id + "-bar").style.width = (value == null ? 0 : Math.max(0, Math.min(100,value))) + "%";
  }
  percent("m-cpu",m.cpu_percent);
  $("m-load").textContent = m.load_1m == null ? "Нет данных о загрузке" : `Load ${m.load_1m.toFixed(2)} · ${m.cpu_count ?? "?"} CPU`;
  $("m-temp").innerHTML = host.cpu == null ? "—" : Number(host.cpu).toFixed(1) + "<small>°C</small>";
  $("m-temp").className = "metric-value " + (host.cpu >= 80 ? "hot" : host.cpu >= 70 ? "warm" : "");
  $("m-fan").textContent = host.fan == null ? "Датчик не передал данные" : `Вентилятор: ${host.fan} / ${host.fan_max}`;
  $("m-pluto").innerHTML = pluto.rf == null ? "—" : Number(pluto.rf).toFixed(1) + "<small>°C</small>";
  $("m-pluto").className = "metric-value " + (pluto.rf >= 80 ? "hot" : pluto.rf >= 70 ? "warm" : "");
  $("m-pluto-soc").textContent = pluto.soc == null ? "Zynq: —" : `Zynq: ${Number(pluto.soc).toFixed(1)} °C`;
  percent("m-ram", m.mem_total ? 100 * m.mem_used / m.mem_total : null);
  $("m-ram-note").textContent = m.mem_total ? `${size(m.mem_used)} / ${size(m.mem_total)}` : "Нет данных о памяти";
  percent("m-disk", m.disk_total ? 100 * m.disk_used / m.disk_total : null);
  $("m-disk-note").textContent = m.disk_total ? `${size(m.disk_used)} / ${size(m.disk_total)}` : "Нет данных о диске";
  const elapsed = connected ? (Date.now() - receivedAt) / 1000 : 0;
  $("m-uptime").textContent = uptime(m.uptime == null ? null : m.uptime + elapsed);
  $("m-panel-uptime").textContent = "Панель: " + uptime(state.uptime == null ? null : state.uptime + elapsed);
}
function drawCaller() {
  const calls = state.calls || [];
  const c = calls.find(isLive) || calls[0];
  const live = !!c && isLive(c);
  $("caller-status").textContent = !connected ? "НЕТ СВЯЗИ" : live ? "В ЭФИРЕ" : c ? "ПОСЛЕДНИЙ ВЫЗОВ" : "ОЖИДАНИЕ";
  $("caller-status").className = "badge" + (live ? " live" : "");
  $("caller-label").textContent = live ? "ТЕКУЩИЙ ВЫЗОВ" : "ТЕКУЩИЙ / ПОСЛЕДНИЙ ВЫЗОВ";
  $("caller-call").textContent = c ? callName(c) : "Тишина в эфире";
  $("caller-id").textContent = c ? `ISSI ${c.src} · TETRA` : "Здесь появится следующий вызов";
  $("caller-group").textContent = c ? c.dst : "—";
  $("caller-duration").textContent = c ? c.end ? fmtDur(c.end-c.ts) : live ? fmtDur(Date.now()/1000-c.ts) : "—" : "—";
  $("caller-route").textContent = c ? c.dir === "из сети" ? "Сеть · Brew / TetraPack → RF" : "RF → Brew / TetraPack" : "Ожидание голосовой активности";
  $("caller-quality").innerHTML = c ? qualityCell(c) : "TETRA · групповой вызов";
  $("caller-time").textContent = c ? stamp(c.ts) : "—";
}
function renderCalls() {
  if (!state) return;
  const query = $("call-search").value.trim().toLowerCase();
  const all = state.calls || [];
  const calls = all.filter(c => (sourceFilter === "all" || (sourceFilter === "net" ? c.dir === "из сети" : c.dir !== "из сети")) && `${callName(c)} ${c.src} ${c.dst}`.toLowerCase().includes(query));
  $("call-count").textContent = all.length;
  $("calls").innerHTML = calls.map(c => `<tr class="${isLive(c) ? "current" : ""}"><td title="${esc(stamp(c.ts))}">${hhmmss(c.ts)}</td><td><strong>${esc(callName(c))}</strong>${callName(c) !== String(c.src) ? `<span class="cell-secondary">${esc(c.src)}</span>` : ""}</td><td>${esc(c.dst)}</td><td><span class="source-tag ${c.dir === "из сети" ? "" : "rf"}">${c.dir === "из сети" ? "NET" : "RF"}</span></td><td>${c.end ? fmtDur(c.end-c.ts) : isLive(c) ? '<span class="ok">В эфире</span>' : "—"}</td><td class="quality-cell" title="${esc(qualityTitle(c))}">${qualityCell(c)}</td></tr>`).join("");
  $("calls-empty").hidden = !!calls.length;
  $("calls-empty").textContent = all.length ? "По этому фильтру вызовов нет" : "Вызовов пока не было";
  $("calls-info").textContent = `${calls.length} из ${all.length} вызовов · последние 50`;
}
function renderSubscribers() {
  const subs = state.subscribers || [];
  $("sub-count").textContent = subs.length;
  $("subs").innerHTML = subs.map(r => `<tr><td><span class="subscriber-call"><svg><use href="#i-radio"/></svg>${esc(r.call || "—")}</span></td><td class="dim">${esc(r.issi)}</td><td>${(r.groups || []).map(esc).join(", ") || "—"}</td><td class="dim">${since(r.since)}</td><td><span class="registration${connected && state.telemetry_link ? "" : " dim"}"><span class="dot ${connected && state.telemetry_link ? "on" : ""}"></span>${connected && state.telemetry_link ? "В сети" : "Нет связи"}</span></td></tr>`).join("");
  $("subs-empty").hidden = !!subs.length;
}
function renderLogs() {
  if (!state) return;
  const kind = $("log-kind").value, query = $("log-search").value.trim().toLowerCase();
  const registrationKinds = new Set(["mm", "reg", "dereg", "attach", "detach", "resync"]);
  const events = (state.events || []).filter(e => (kind === "all" || (kind === "mm" ? registrationKinds.has(e.kind) : e.kind === kind)) && `${e.text} ${e.source}`.toLowerCase().includes(query));
  $("log").innerHTML = events.map(e => `<div class="log-row k-${esc(e.kind)}"><time>${stamp(e.ts)}</time><span class="src">${esc(e.source)}</span><span class="log-text">${esc(e.text)}</span></div>`).join("");
  $("log-empty").hidden = !!events.length;
  $("log-empty").textContent = state.events?.length ? "Нет событий по этому фильтру" : "Событий пока нет";
  $("log-info").textContent = `${events.length} из ${state.events?.length || 0} событий · последние 120`;
}
function drawNet() {
  const nq = state.net_quality || {};
  $("n-calls").textContent = nq.calls ?? "—";
  const impaired = (nq.bad || 0) + (nq.warn || 0);
  $("n-bad").textContent = nq.calls ? impaired : "—";
  $("n-bad").className = nq.bad ? "bad" : impaired ? "warm" : "";
  $("n-jit").textContent = nq.calls ? Number(nq.jitter_max || 0).toFixed(0) : "—";
  const done = (state.calls || []).filter(c => c.dir === "из сети" && c.end).slice(0,30).reverse();
  if (!done.length) { $("nchart").innerHTML = ""; return; }
  const W=320, H=90, PAD=4, top=Math.max(40,...done.map(c=>c.jitter_ms||0));
  const y = v => H-PAD-(H-2*PAD)*Math.min(v,top)/top, slot=(W-2*PAD)/30, bw=slot*.7;
  $("nchart").innerHTML = `<line class="thr" x1="0" x2="320" y1="${y(20)}" y2="${y(20)}"/>` + done.map((c,i) => {
    const h=Math.max(3,H-PAD-y(c.jitter_ms||0)), x=PAD+slot*(30-done.length+i)+(slot-bw)/2;
    const q=["ok","warn","bad"].includes(c.q)?c.q:"ok";
    return `<rect class="b-${q}" x="${x}" y="${H-PAD-h}" width="${bw}" height="${h}"><title>${esc(hhmmss(c.ts)+" · "+qualityTitle(c))}</title></rect>`;
  }).join("");
}
function tempClass(v) { return "t-val" + (v == null ? "" : v >= 80 ? " hot" : v >= 70 ? " warm" : ""); }
function drawTemps() {
  for (const [id,key] of [["t-rf","rf"],["t-soc","soc"]]) {
    const v=state.temp_now?.[key];
    $(id).textContent=v==null?"—":Number(v).toFixed(1)+" °C";
    $(id).className=tempClass(v);
  }
  drawChart($("chart"),$("t-range"),state.temps||[],["soc","rf"]);
  const host=state.host_now || {};
  $("h-cpu").textContent=host.cpu==null?"—":Number(host.cpu).toFixed(1)+" °C";
  $("h-cpu").className=tempClass(host.cpu);
  $("h-fan").textContent=host.fan==null?"—":host.fan===0?"Выкл.":`${host.fan} / ${host.fan_max}`;
  drawChart($("hchart"),$("h-range"),state.host_temps||[],["cpu"]);
  if (!state.host_now && !state.host_temps?.length) $("h-range").textContent="На этом хосте нет данных датчика";
}
function drawChart(svg,range,pts,keys) {
  const panel=svg.closest(".panel"), scale=panel.querySelector(".chart-scale"), time=panel.querySelector(".chart-time");
  pts=pts.filter(p=>Number.isFinite(p.ts)).slice().sort((a,b)=>a.ts-b.ts);
  const vals=pts.flatMap(p=>keys.map(k=>p[k])).filter(Number.isFinite);
  if(!vals.length){svg.innerHTML="";scale.textContent="";time.textContent="";range.textContent="Нет измерений температуры";return;}
  const W=320,H=90,PAD=6;
  let lo=Math.min(...vals),hi=Math.max(...vals);
  const margin=Math.max(2,(hi-lo)*.1);lo=Math.floor(lo-margin);hi=Math.ceil(hi+margin);
  const t0=pts[0].ts,t1=pts[pts.length-1].ts;
  const x=p=>t1===t0?W/2:PAD+(W-2*PAD)*(p.ts-t0)/(t1-t0);
  const y=v=>PAD+(H-2*PAD)*(1-(v-lo)/(hi-lo));
  const deltas=pts.slice(1).map((p,i)=>p.ts-pts[i].ts).filter(d=>d>0).sort((a,b)=>a-b);
  const gap=deltas.length?deltas[Math.floor(deltas.length/2)]*2.5:Infinity;
  const labels={rf:"Радиотракт AD9363",soc:"Кристалл Zynq",cpu:"Процессор"};
  const series=key=>{
    const segments=[];let segment=[];
    for(const p of pts){
      if(!Number.isFinite(p[key])||(segment.length&&p.ts-segment[segment.length-1].ts>gap)){
        if(segment.length)segments.push(segment);segment=[];
      }
      if(Number.isFinite(p[key]))segment.push(p);
    }
    if(segment.length)segments.push(segment);
    return segments.map(points=>points.length===1
      ? `<circle class="sample ${key}" cx="${x(points[0]).toFixed(1)}" cy="${y(points[0][key]).toFixed(1)}" r="2.5"><title>${labels[key]} · ${points[0][key].toFixed(1)} °C</title></circle>`
      : `<polyline class="${key}" points="${points.map(p=>x(p).toFixed(1)+","+y(p[key]).toFixed(1)).join(" ")}"><title>${labels[key]}</title></polyline>`).join("");
  };
  svg.innerHTML=[hi,(lo+hi)/2,lo].map(v=>`<line class="grid" x1="0" x2="320" y1="${y(v)}" y2="${y(v)}"/>`).join("")+keys.map(series).join("");
  scale.innerHTML=[hi,(lo+hi)/2,lo].map(v=>`<span>${v.toFixed(1)}°</span>`).join("");
  const clock=ts=>new Date(ts*1000).toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit",hour12:false});
  time.innerHTML=[t0,(t0+t1)/2,t1].map(ts=>`<span>${clock(ts)}</span>`).join("");
  const mins=Math.round((t1-t0)/60);
  const duration=mins<60?mins+" мин":(mins/60).toFixed(1)+" ч";
  range.textContent=`Измерений: ${pts.length} · ${pts.length===1?"ожидаем следующего":duration} · обновлено ${hhmmss(t1)}`;
}
function result(id,text,ok) { $(id).className="result"+(ok==null?"":ok?" ok":" bad"); $(id).textContent=text; }
function sendCommand(req,type,waiting) {
  if(demo||!connected||!ws||ws.readyState!==WebSocket.OPEN){result(resultTypes[type],demo?"В демонстрации команды отключены.":"Нет связи с панелью.",false);return false;}
  if(pending.has(type))return false;
  try { ws.send(JSON.stringify(req)); } catch { result(resultTypes[type],"Не удалось отправить команду.",false);return false; }
  pending.add(type);result(resultTypes[type],waiting);updateControls();return true;
}
function connect() {
  ws=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/ws");
  ws.onopen=()=>setConnection(true);
  ws.onclose=()=>{
    for(const type of pending)result(resultTypes[type],"Связь потеряна. Результат команды неизвестен.",false);
    pending.clear();setConnection(false);setTimeout(connect,2000);
  };
  ws.onerror=()=>ws.close();
  ws.onmessage=ev=>{
    let msg;try{msg=JSON.parse(ev.data);}catch{return;}
    if(msg.type==="snapshot"){render(msg);return;}
    if(msg.type==="message_waiting"&&resultTypes[msg.for_type]){result(resultTypes[msg.for_type],msg.text);return;}
    const id=resultTypes[msg.type];if(!id)return;
    pending.delete(msg.type);
    const success={sds_result:"БС приняла SDS"+(msg.dest?" для "+msg.dest:"")+". Доставка на рацию не подтверждена.",callsign_result:"Кэш сброшен, обновляю справочник.",power_result:"Компьютер выключается. Панель отключится.",station_result:"Команда принята.",home_display_result:"БС приняла экранный текст"+(msg.destinations?" для "+msg.destinations.join(", "):"")+". Отображение на рации не подтверждено."};
    result(id,msg.ok?success[msg.type]:"Не выполнено: "+(msg.error||"неизвестная ошибка"),msg.ok&&["sds_result","home_display_result"].includes(msg.type)?null:msg.ok);
    if(msg.type==="sds_result"&&msg.ok){$("text").value="";$("text-count").textContent="0 / 120";}
    updateControls();
  };
}
async function demoPoll() {
  try {
    const response=await fetch("/demo.json",{cache:"no-store"});
    if(!response.ok)throw new Error("Preview unavailable");
    const data=await response.json();
    if(data.demo!==true)throw new Error("Not demo data");
    setConnection(true);render(data);
  }catch{setConnection(false);}
}
function setView(view) {
  if(!["overview","live","logs","admin"].includes(view))view="overview";
  document.body.dataset.view=view;
  $("logs-view").hidden=view!=="logs";$("admin-view").hidden=view!=="admin";
  $("page-title").innerHTML=({overview:"Обзор станции",live:"Сейчас в эфире",logs:"Журнал событий",admin:"Управление"}[view])+'<span class="heading-dot">.</span>';
  document.querySelectorAll("[data-view].nav-button").forEach(b=>{b.classList.toggle("active",b.dataset.view===view);b.setAttribute("aria-pressed",b.dataset.view===view);});
  $("simple").hidden=view!=="overview";
}
function applyTheme(value) {
  const mode=["dark","light","auto"].includes(value)?value:"dark";
  $("theme").value=mode;
  document.documentElement.dataset.theme=mode==="auto"?(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"):mode;
  storage.set("theme",mode);
}
document.querySelectorAll(".nav-button").forEach(b=>b.onclick=()=>{location.hash=b.dataset.view;});
window.addEventListener("hashchange",()=>setView(location.hash.slice(1)));
$("theme").onchange=()=>applyTheme($("theme").value);
matchMedia("(prefers-color-scheme: dark)").addEventListener("change",()=>{if($("theme").value==="auto")applyTheme("auto");});
$("simple").onclick=()=>{const on=!document.body.classList.contains("simple");document.body.classList.toggle("simple",on);$("simple").setAttribute("aria-pressed",on);storage.set("simple",String(on));};
document.querySelectorAll("[data-filter]").forEach(b=>b.onclick=()=>{sourceFilter=b.dataset.filter;document.querySelectorAll("[data-filter]").forEach(el=>{el.classList.toggle("selected",el===b);el.setAttribute("aria-pressed",el===b);});renderCalls();});
$("call-search").oninput=renderCalls;
$("log-search").oninput=renderLogs;$("log-kind").onchange=renderLogs;
$("dest").onchange=updateControls;
$("source").onchange=updateControls;
$("hmd-dest").onchange=updateControls;
$("hmd-source").onchange=updateControls;
$("hmd-text").oninput=updateControls;
$("hmd").onsubmit=ev=>{ev.preventDefault();const text=$("hmd-text").value.trim(),dest=$("hmd-dest").value,source=$("hmd-source").value;if(!text||!dest||!source||!state?.control_link)return;const [pid,layout]=$("hmd-mode").value.split("/");sendCommand({cmd:"home_display",dest:+dest,source:+source,text,pid:+pid,layout},"home_display_result","Передаю текст БС…");};
$("text").oninput=()=>{$("text-count").textContent=$('text').value.length+" / 120";updateControls();};
$("sds").onsubmit=ev=>{ev.preventDefault();const dest=$("dest").value,source=$("source").value,text=$("text").value.trim();if(!dest||!source||!text||!state?.control_link)return;sendCommand({cmd:"send_sds",dest:+dest,source:+source,text},"sds_result","Передаю SDS БС…");};
$("b-start").onclick=()=>sendCommand({cmd:"station",action:"start"},"station_result","Запускаю станцию…");
$("b-stop").onclick=()=>{if(confirm("Остановить станцию и выключить её автозапуск?\n\nПередатчик замолчит, рации потеряют соту. После перезагрузки станция сама не поднимется."))sendCommand({cmd:"station",action:"stop"},"station_result","Останавливаю…");};
$("b-reset-calls").onclick=()=>sendCommand({cmd:"reset_callsigns"},"callsign_result","Обновляю справочник…");
$("b-power").onclick=()=>{const word=prompt("Выключить компьютер станции?\n\nСтанция остановится, панель отключится. Для включения потребуется физический доступ.\n\nДля подтверждения введите: выключить");if(word===null)return;if(word.trim().toLowerCase()!=="выключить"){result("ctl-result","Питание не выключено: подтверждение не совпало.",false);return;}sendCommand({cmd:"power",action:"off"},"power_result","Выключаю питание…");};
$("download-log").onclick=()=>{
  const lines=(state?.events||[]).map(e=>`${new Date(e.ts*1000).toISOString()} [${e.source}] [${e.kind}] ${e.text}`);
  const url=URL.createObjectURL(new Blob([lines.join("\n")+"\n"],{type:"text/plain;charset=utf-8"}));
  const a=document.createElement("a");a.href=url;a.download="tetra-events-"+new Date().toISOString().slice(0,10)+".log";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
};
function tick() {
  const d=new Date();$("clock").textContent=d.toLocaleTimeString("ru-RU",{hour12:false});$("date").textContent=d.toLocaleDateString("ru-RU",{day:"numeric",month:"long",year:"numeric"});
  if(state){drawCaller();drawMetrics();}
}
$("tz").textContent=Intl.DateTimeFormat().resolvedOptions().timeZone;
applyTheme(storage.get("theme","dark"));
document.body.classList.toggle("simple",storage.get("simple","false")==="true");
$("simple").setAttribute("aria-pressed",document.body.classList.contains("simple"));
setView(location.hash.slice(1));tick();setInterval(tick,1000);
if(demo){$("demo-banner").hidden=false;demoPoll();setInterval(demoPoll,2000);}else{connect();}
