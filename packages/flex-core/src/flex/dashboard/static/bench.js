// Bench: one box per instrument, read live. The instrument panel: write a value, see it read back.
"use strict";

// composites first, each followed by its parts
function instrumentOrder(s) {
  const names = Object.keys(s.instruments), placed = new Set(), order = [];
  const place = (n) => {
    if (placed.has(n) || !s.instruments[n]) return;
    placed.add(n); order.push(n);
    Object.values(s.instruments[n].uses || {}).forEach(place);
  };
  names.filter(n => !s.instruments[n].part_of).forEach(place);
  names.forEach(place);
  return order;
}

const driverName = (cls) => String(cls || "").split(".").slice(-2).join(".");
const isArrayParam = (key) => Array.isArray(ST.values.get(key)?.v);
// the two readings a box shows large: the first two that can be read and are not traces
const headline = (name, inst) => Object.entries(inst.parameters)
  .filter(([p, m]) => m.gettable && !isArrayParam(`${name}.${p}`)).slice(0, 2).map(([p]) => p);

const pinKey = () => `flex-pins:${address()}`;
const pins = () => JSON.parse(localStorage.getItem(pinKey()) || "[]").filter(k => meta(k));
function pin(key, on) {
  const list = pins().filter(k => k !== key);
  if (on) list.push(key);
  localStorage.setItem(pinKey(), JSON.stringify(list));
  renderPins();
}

function renderPins() {
  const box = $("#pins");
  if (!box) return;
  const list = pins();
  box.innerHTML = list.map(k => {
    const [i, ...p] = k.split(".");
    return `<div class="pin"><div class="k"><span>${esc(i)} · ${esc(p.join("."))}</span><span class="x" title="Unpin" onclick="pin('${esc(k)}', false)">×</span></div><div class="v" data-v="${esc(k)}"></div></div>`;
  }).join("") + `<div class="pin add">${list.length ? "" : "No pinned readings. "}Hover a reading below and click "pin" to keep it here. Pins are kept on this PC, for this station.</div>`;
  paintAll(box);
}

function renderFeed(box, inst = "") {
  if (!box) return;
  const items = ST.feed.filter(f => !inst || f.inst === inst).slice(0, 80);
  box.innerHTML = items.length ? items.map(f => `<div><time>${hhmmss(f.ts)}</time><span class="who" title="${esc(f.who)}">${esc(f.who)}</span><span class="w ${f.cls}">${esc(f.text)}</span></div>`).join("")
    : `<p class="empty">Writes to ${inst ? "this instrument" : "the instruments"} show here as they happen, from you, from runs and from other clients.</p>`;
}

function renderNow() {
  const box = $("#now");
  if (!box) return;
  const run = activeRun();
  if (run) {
    const r = ST.runs?.find(x => x.id === run.id) || run;
    box.innerHTML = `<h2><span class="dot run"></span>Running now<span class="r"><a href="#live/${esc(r.id)}">open live view</a></span></h2>
      <div class="nowrun"><div>${esc(runName(r))}</div><div class="dim n" style="font-size:12.5px">${esc(ORIGIN[r.origin || ""] ?? r.origin)}${r.started ? ` · started ${hhmm(r.started)} · ${span(Date.now() / 1000 - r.started)}` : ""}</div></div>`;
  } else {
    const last = (ST.runs || []).find(r => r.status !== "pending");
    box.innerHTML = `<h2><span class="dot"></span>No run<span class="r"><a href="#runs">runs</a></span></h2>
      <div class="nowrun dim">${last ? `Last: <a href="#live/${esc(last.id)}">${esc(runName(last))}</a>, ${RUN_WORD[last.status] || last.status} ${whenText(last.finished || last.started)}.` : "Nothing has run on this PC yet."}</div>`;
  }
}

function leaseLine() {
  const l = ST.station?.lease;
  return l ? `<span class="tag" title="A run holds the station: writes from anyone else are refused, reads stay open.">in use by run ${esc(l)}</span>` : "";
}

function benchModule(name, inst) {
  const heads = headline(name, inst);
  const parts = Object.entries(inst.uses || {}).map(([slot, part]) => part ? `${slot}: ${part}` : `${slot}: built in`);
  const rows = Object.entries(inst.parameters).filter(([p]) => !heads.includes(p)).map(([p, m]) => {
    const key = `${name}.${p}`;
    const mid = isArrayParam(key) ? `<canvas data-s="${esc(key)}"></canvas>`
      : numericLimits(m.limits) ? `<div class="lim" data-lim="${esc(key)}" title="allowed ${esc(limitText(m.limits, m.unit))}"><div class="a"></div><div class="x"></div></div>` : "<span></span>";
    return `<div class="row"><span class="k" title="${esc(m.doc || p)}">${esc(p)}</span>${mid}<span class="v" data-v="${esc(key)}"></span></div>`;
  }).join("");
  return `<div class="mod" onclick="go('inst','${esc(name)}')">
    <div class="t"><span class="dot ok"></span><b>${esc(name)}</b>
      ${inst.part_of ? `<span class="tag dim" title="Changed only through ${esc(inst.part_of)}">part of ${esc(inst.part_of)}</span>` : ""}
      ${parts.length ? `<span class="tag dim" title="Built from these instruments">${esc(parts.join(" · "))}</span>` : ""}
      <span class="drv" title="${esc(inst.class)} · ${esc(inst.address || "")}">${esc(driverName(inst.class))}</span></div>
    ${heads.length ? `<div class="heads">${heads.map(p => {
      const key = `${name}.${p}`;
      return `<div><div class="k"><span title="${esc(inst.parameters[p].doc || "")}">${esc(p)}</span><span class="pinme" onclick="event.stopPropagation();pin('${esc(key)}', true)">pin</span></div>
        <div class="v" data-v="${esc(key)}"></div><canvas data-s="${esc(key)}"></canvas></div>`;
    }).join("")}</div>` : ""}
    ${rows ? `<div class="prm">${rows}</div>` : '<p class="empty">No parameters: used through its operations.</p>'}</div>`;
}

function deadModule(name, why, local) {
  return `<div class="mod dead"><div class="t"><span class="dot bad"></span><b>${esc(name)}</b><span class="drv">not connected</span></div>
    <div class="err">Did not connect when the station started.<code>${esc(why)}</code>
      ${local ? `<button class="btn" onclick="retryStation()">Retry (restarts the station)</button> ` : ""}<button class="btn" onclick="go('setup','config')">Edit in Setup</button></div></div>`;
}

async function retryStation() {
  const run = activeRun();
  if (!await ask("Restart the station?", run ? `Run ${runName(run)} is aborted first, with its cleanup. Then every instrument is connected again.` : "Every instrument is connected again, including the ones that failed.", "Restart", !!run)) return;
  try { await post("/api/app/restart"); toast("Station restarted"); } catch (e) { toast("Restart failed", esc(e.message), true); }
  await loadStation();
}

function stationDown(s) {
  const local = !ST.target;
  return `<div class="head"><h1>Bench</h1><span class="dim">${esc(s.address || "")}</span></div>
    <div class="box"><h2><span class="dot bad"></span>The station is not reachable</h2>
      <p class="empty">${esc(s.error || "")}<br><br>${local
        ? (ST.app?.error ? `It did not start: ${esc(ST.app.error)}<br><br>` : "") + '<button class="btn primary" onclick="appAction(\'start\')">Start station</button> or <a href="#setup">connect to another station</a>.'
        : 'Start FLEX on that PC (<code>flex serve</code> or the tray icon), or <a href="#" onclick="useLocal();return false">go back to this PC\'s station</a>.'}</p></div>`;
}

// read the headline values nobody has read yet, once
const askedOnce = new Set();
async function readMissing(keys) {
  for (const key of keys) {
    if (ST.values.has(key) || askedOnce.has(key)) continue;
    askedOnce.add(key);
    const i = key.indexOf(".");
    try { await post("/api/stations/get", { address: address(), instrument: key.slice(0, i), parameter: key.slice(i + 1) }); } catch (e) { /* shown as – */ }
  }
}

VIEWS.bench = async (main) => {
  const s = ST.station?.ok ? ST.station : await loadStation();
  if (ST.view !== "bench") return;
  ST.hooks.reshape = route;
  if (!s.ok) { main.innerHTML = stationDown(s); return; }
  const order = instrumentOrder(s);
  main.innerHTML = `<div class="head"><h1>Bench</h1><span class="dim">Every instrument on <b>${esc(s.station)}</b>, read live.</span><span id="lease">${leaseLine()}</span>
      <div class="tools"><button class="btn" onclick="openPalette()">Set a value<kbd>Ctrl K</kbd></button></div></div>
    <div class="pins" id="pins"></div>
    <div class="side">
      <div class="mods">${order.map(n => benchModule(n, s.instruments[n])).join("")}${Object.entries(s.failed || {}).map(([n, why]) => deadModule(n, why, s.local)).join("")}
        ${!order.length && !Object.keys(s.failed || {}).length ? '<div class="box"><p class="empty">This station has no instruments. Add them to flex.toml in Setup.</p></div>' : ""}</div>
      <div class="stack"><div class="box" id="now"></div>
        <div class="box"><h2>Writes to instruments<span class="r">who changed what</span></h2><div class="feed" id="feed"></div></div></div>
    </div>`;
  renderPins(); renderNow(); renderFeed($("#feed"));
  paintAll();
  ST.hooks.event = () => renderFeed($("#feed"));
  ST.hooks.runs = renderNow;
  ST.hooks.tick = renderNow;
  ST.hooks.station = () => { $("#lease").innerHTML = leaseLine(); };
  ST.hooks.resize = () => paintAll();
  readMissing(order.flatMap(n => headline(n, s.instruments[n]).map(p => `${n}.${p}`)));
};

// -- the instrument panel -----------------------------------------------------------

const rowState = new Map();  // key -> {cls, text, ts}: what the last write from here did

function stepOf(v, m) {
  if (isNum(v) && v !== 0) return Math.pow(10, Math.floor(Math.log10(Math.abs(v))) - 1);
  if (numericLimits(m.limits)) return Math.pow(10, Math.floor(Math.log10((m.limits.max - m.limits.min) / 100)));
  return 0.1;
}
const plain = (v) => isNum(v) ? String(+v.toPrecision(7)) : v === null || v === undefined ? "" : String(v);

function paramRow(name, p, m, owned) {
  const key = `${name}.${p}`, k = esc(key), settable = m.settable && !owned;
  const opts = m.limits?.one_of;
  let control;
  if (settable && opts) control = `<div class="choice" data-choice="${k}">${opts.map(o => `<button data-o="${esc(o)}" onclick="writeRow('${k}', ${esc(JSON.stringify(o))})">${esc(o)}</button>`).join("")}</div>`;
  else if (settable) control = `<div class="step"><button title="Step down and write" onclick="nudge('${k}',-1)">−</button><input data-in="${k}" spellcheck="false" onkeydown="rowKey(event,'${k}')" oninput="this.dataset.dirty=1"><span class="u">${esc(m.unit || "")}</span><button title="Step up and write" onclick="nudge('${k}',1)">+</button></div>`;
  else control = `<div class="val" data-v="${k}"></div>`;
  const mid = isArrayParam(key) ? `<canvas data-s="${k}"></canvas>`
    : numericLimits(m.limits) ? `<div class="lim" data-lim="${k}" title="allowed ${esc(limitText(m.limits, m.unit))}"><div class="a"></div><div class="x"></div></div>`
    : settable && !opts ? `<div class="val dim" data-v="${k}"></div>` : "<span></span>";
  const sub = owned ? `changed through ${owned}` : m.limits ? limitText(m.limits, m.unit) : !m.settable ? "read only" : m.doc;
  return `<div class="prow"><div class="k"><code title="${esc(m.doc || "")}">${esc(p)}</code><small>${esc(sub || "")}</small></div>${control}${mid}<span class="s" data-st="${k}"></span></div>`;
}

function rowStatus(key) {
  const el = $(`[data-st="${CSS.escape(key)}"]`);
  if (!el) return;
  const st = rowState.get(key), val = ST.values.get(key), m = meta(key);
  if (st && Date.now() - st.ts < 20000) { el.className = "s " + st.cls; el.textContent = st.text; return; }
  el.className = "s";
  el.textContent = val ? `read ${ago(val.ts)}` : m?.gettable ? "not read yet" : "write only";
}

// keep each idle input showing the instrument's value, and the on/off buttons lit
function syncRow(key) {
  const val = ST.values.get(key);
  const input = $(`[data-in="${CSS.escape(key)}"]`);
  if (input && document.activeElement !== input && !input.dataset.dirty && val) input.value = plain(val.v);
  const choice = $(`[data-choice="${CSS.escape(key)}"]`);
  if (choice) choice.querySelectorAll("button").forEach(b => b.classList.toggle("on", val !== undefined && String(val.v) === b.dataset.o));
  rowStatus(key);
}

async function writeRow(key, raw) {
  const m = meta(key), input = $(`[data-in="${CSS.escape(key)}"]`);
  const parsed = typeof raw === "string" || raw === undefined ? parseValue(raw ?? input?.value ?? "", m) : { value: raw };
  const set = (cls, text) => { rowState.set(key, { cls, text, ts: Date.now() }); rowStatus(key); };
  if (parsed.error) return set("e", parsed.error);
  set("p", "sent…");
  try {
    const r = await writeParam(key, parsed.value);
    if (input) { delete input.dataset.dirty; input.value = plain(r.back ?? parsed.value); }
    if (r.back === undefined) set("y", "sent");
    else if (isNum(r.back) && isNum(parsed.value) ? Math.abs(r.back - parsed.value) <= Math.abs(parsed.value) * 1e-6 + 1e-15 : String(r.back) === String(parsed.value))
      set("y", `read back ${fmtText(r.back, m.unit)}`);
    else set("w", `read back ${fmtText(r.back, m.unit)} (asked ${fmtText(parsed.value, m.unit)})`);
    syncRow(key);
  } catch (e) { set("e", `refused: ${e.message}`); }
}

function nudge(key, dir) {
  const m = meta(key), input = $(`[data-in="${CSS.escape(key)}"]`);
  const parsed = parseValue(input.value, { ...m, limits: null });
  const v = isNum(parsed.value) ? parsed.value : isNum(ST.values.get(key)?.v) ? ST.values.get(key).v : 0;
  input.value = plain(+(v + dir * stepOf(v, m)).toPrecision(10));
  writeRow(key);
}

// ↑ ↓ change the digit under the cursor (Shift: ×10), Enter writes, Esc puts back the instrument's value
function rowKey(e, key) {
  const el = e.target;
  if (e.key === "Enter") { e.preventDefault(); writeRow(key); return; }
  if (e.key === "Escape") { delete el.dataset.dirty; el.blur(); syncRow(key); return; }
  if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
  e.preventDefault();
  const s = el.value.trim(), num = Number(s);
  if (!Number.isFinite(num) || /e/i.test(s)) return;
  const pos = el.selectionStart, dot = s.includes(".") ? s.indexOf(".") : s.length;
  let p = dot - pos;
  if (p < 0) p += 1;
  const dec = Math.max((s.split(".")[1] || "").length, p < 0 ? -p : 0);
  el.value = (num + Math.pow(10, p) * (e.shiftKey ? 10 : 1) * (e.key === "ArrowUp" ? 1 : -1)).toFixed(dec);
  el.dataset.dirty = 1;
  el.setSelectionRange(pos, pos);
}

async function readAll(name) {
  const inst = ST.station?.instruments?.[name];
  if (!inst) return;
  for (const [p, m] of Object.entries(inst.parameters)) {
    if (!m.gettable) continue;
    try { await post("/api/stations/get", { address: address(), instrument: name, parameter: p }); }
    catch (e) { rowState.set(`${name}.${p}`, { cls: "e", text: `read failed: ${e.message}`, ts: Date.now() }); rowStatus(`${name}.${p}`); }
  }
}

// the [instruments.<name>.safe] table of this PC's flex.toml, read as plain lines
async function safeState(name) {
  if (!ST.station?.local) return null;
  const { text } = await api("/api/config/raw");
  const out = [];
  let inside = false;
  for (const line of text.split(/\r?\n/)) {
    const t = line.replace(/#.*$/, "").trim();
    if (t.startsWith("[")) { inside = t === `[instruments.${name}.safe]`; continue; }
    const kv = inside && /^("?[\w.\-]+"?)\s*=\s*(.+)$/.exec(t);
    if (kv) out.push([kv[1].replace(/"/g, ""), kv[2]]);
  }
  return out;
}

VIEWS.inst = async (main, name) => {
  const s = ST.station?.ok ? ST.station : await loadStation();
  if (ST.view !== "inst") return;
  ST.hooks.reshape = route;
  const inst = s.ok && s.instruments[name];
  if (!inst) {
    const why = s.failed?.[name];
    main.innerHTML = `<div class="head"><a class="crumb" href="#bench">Bench</a><span class="faint">/</span><h1>${esc(name)}</h1></div>
      <div class="box"><p class="empty">${why ? `Not connected: <code class="bad-t">${esc(why)}</code>` : "This station has no instrument of that name."}</p></div>`;
    return;
  }
  const heads = headline(name, inst), owned = inst.part_of;
  const ops = Object.entries(inst.methods || {}).filter(([op]) => op !== "idn" && op !== "add_sim_parameter");
  const parts = Object.entries(inst.uses || {}).map(([slot, part]) => part ? `${slot}: ${part}` : `${slot}: built in`);
  main.innerHTML = `<div class="head"><a class="crumb" href="#bench">Bench</a><span class="faint">/</span><h1>${esc(name)}</h1>
      <span class="dim">${esc(inst.class)}${inst.address ? ` · <code>${esc(inst.address)}</code>` : ""}${owned ? ` · part of ${esc(owned)}` : ""}${parts.length ? ` · ${esc(parts.join(", "))}` : ""}</span>${leaseLine()}
      <div class="tools"><button class="btn" onclick="readAll('${esc(name)}')">Read all</button></div></div>
    <div class="side">
      <div class="box">
        ${heads.length ? `<div class="heads big">${heads.map(p => `<div><div class="k">${esc(p)}<span class="pinme" onclick="pin('${esc(name + "." + p)}', true)">pin</span></div><div class="v" data-v="${esc(name + "." + p)}"></div><canvas data-s="${esc(name + "." + p)}"></canvas></div>`).join("")}</div>` : ""}
        ${Object.entries(inst.parameters).map(([p, m]) => paramRow(name, p, m, owned)).join("") || '<p class="empty">No parameters.</p>'}
        <div class="why">↑ ↓ change the digit under the cursor, Shift for ×10. <b>Enter</b> writes, Esc puts the value back; − and + step and write.
          The row says <span style="color:var(--brand)">sent</span>, then <span class="ok-t">read back</span>, or why the station refused. Accepts 100m, 1e-3, 0.1 V.</div>
      </div>
      <div class="stack">
        <div class="box"><h2>History<span class="r">since this page opened</span></h2><div class="feed" id="ifeed"></div></div>
        <div class="box"><h2>Safe state<span class="r">what Make safe does here</span></h2><div id="safe"><p class="empty">…</p></div></div>
        ${ops.length ? `<div class="box"><h2>Operations<span class="r">${ops.length}, called from scripts</span></h2><div class="ops">${ops.map(([, op]) => `<div><code>${esc(op.signature)}</code> <span class="faint">${op.read ? "reads" : "writes"}</span>
          ${Object.keys(op.limits || {}).length ? `<div class="d">${Object.entries(op.limits).map(([a, l]) => `${esc(a)}: ${esc(limitText(l))}`).join(" · ")}</div>` : ""}
          ${op.doc ? `<div class="d">${esc(op.doc.split("\n\n")[0])}</div>` : ""}</div>`).join("")}</div></div>` : ""}
      </div>
    </div>`;
  const keys = Object.keys(inst.parameters).map(p => `${name}.${p}`);
  paintAll();
  keys.forEach(syncRow);
  renderFeed($("#ifeed"), name);
  ST.hooks.event = (e) => {
    renderFeed($("#ifeed"), name);
    if (!e.parameter?.startsWith(name + ".")) return;
    if (e.kind === "set") {  // a write from anywhere replaces what this row last said
      const st = rowState.get(e.parameter), mine = ST.mine.get(e.parameter);
      if (st?.cls === "e" && mine?.ok && mine.ms > st.ts) rowState.delete(e.parameter);  // written from here since it failed
      const input = $(`[data-in="${CSS.escape(e.parameter)}"]`);
      if (input && document.activeElement !== input) delete input.dataset.dirty;
    }
    syncRow(e.parameter);
  };
  ST.hooks.tick = () => keys.forEach(rowStatus);
  ST.hooks.station = () => {};
  ST.hooks.resize = () => paintAll();
  readMissing(keys.filter(k => meta(k).gettable && meta(k).settable));
  safeState(name).then(rows => {
    const box = $("#safe");
    if (!box) return;
    box.innerHTML = rows === null ? '<p class="empty">Set in that station\'s own flex.toml.</p>'
      : rows.length ? `<table><tbody>${rows.map(([k, v]) => `<tr><td><code>${esc(k)}</code></td><td class="num">${esc(v)}</td></tr>`).join("")}</tbody></table>`
      : `<p class="empty">None in flex.toml. Make safe leaves ${esc(name)} as it is unless its driver has a safe state of its own.</p>`;
  }).catch(() => {});
};
