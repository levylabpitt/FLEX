// The dashboard's shell: state, the API, the top bar, navigation, the event socket,
// Make safe and the command line. Pages are in bench.js, runs.js and setup.js.
"use strict";

const $ = (s, root = document) => root.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hhmmss = (sec) => new Date(sec * 1000).toLocaleTimeString([], { hour12: false });
const hhmm = (sec) => new Date(sec * 1000).toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit" });
const minus = (s) => String(s).replace(/^-/, "−");
function span(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
}
function ago(sec) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - sec));
  return s < 2 ? "just now" : s < 60 ? `${s} s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`;
}
const sameDay = (a, b) => new Date(a * 1000).toDateString() === new Date(b * 1000).toDateString();
const whenText = (sec) => sameDay(sec, Date.now() / 1000) ? hhmm(sec) : new Date(sec * 1000).toLocaleDateString([], { day: "numeric", month: "short" }) + " " + hhmm(sec);

// -- state -------------------------------------------------------------------

const ST = {
  app: null,          // /api/app: this PC's station and runner
  station: null,      // /api/stations: the station shown (this PC's, or one connected in Setup)
  target: JSON.parse(sessionStorage.getItem("flex-target") || "null"),  // null: this PC's station
  runs: null, runsError: "",
  values: new Map(),  // "inst.param" -> {v, ts, kind}
  hist: new Map(),    // "inst.param" -> numbers, for sparklines
  sets: [],           // every write seen on the socket: {ts, key, value, unit, inst}, for the station timeline
  feed: [],           // writes to instruments, newest first: {ts, who, text, cls, inst}
  mine: new Map(),    // "inst.param" -> {ms, value} of a write this page sent, to name it "you" in the feed
  hooks: {},          // the open page's handlers: event, tick, station, runs, key
  safeReport: null,
};
const HIST = 300;

const address = () => ST.station?.address || "";
const meta = (key) => {
  const i = key.indexOf("."), inst = ST.station?.instruments?.[key.slice(0, i)];
  return inst?.parameters?.[key.slice(i + 1)];
};

async function api(path, options = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : r.statusText);
  }
  return r.json();
}
const post = (path, body = {}) => api(path, { method: "POST", body: JSON.stringify(body) });

// -- values: formatting and parsing -------------------------------------------

const isNum = (v) => typeof v === "number" && Number.isFinite(v);
// [number text, unit with SI prefix]
function fmtParts(v, unit = "") {
  if (v === null || v === undefined) return ["–", ""];
  if (Array.isArray(v)) return [`${v.length} points`, ""];
  if (typeof v === "boolean") return [v ? "true" : "false", unit];
  if (!isNum(v)) return [String(v), unit];
  if (v === 0) return ["0", unit];
  const s = siScale(Math.abs(v), unit);
  if (s.k !== 1 || s.unit !== unit) return [minus((v / s.k).toPrecision(4)), s.unit];
  const a = Math.abs(v);
  return [minus(a >= 1e5 || a < 1e-3 ? v.toExponential(3) : String(+v.toPrecision(5))), unit];
}
const fmtText = (v, unit) => { const [n, u] = fmtParts(v, unit); return u ? `${n} ${u}` : n; };
const fmtHtml = (v, unit) => { const [n, u] = fmtParts(v, unit); return `${esc(n)}${u ? `<small>${esc(u)}</small>` : ""}`; };
const limitText = (l, unit = "") => !l ? "" : l.one_of ? l.one_of.join(" | ")
  : `${l.min !== undefined && l.min !== null ? fmtText(l.min, unit) : "−∞"} to ${l.max !== undefined && l.max !== null ? fmtText(l.max, unit) : "∞"}`;
const numericLimits = (l) => l && isNum(l.min) && isNum(l.max) && l.max > l.min;

const SI = { p: 1e-12, n: 1e-9, u: 1e-6, "µ": 1e-6, m: 1e-3, "": 1, k: 1e3, M: 1e6, G: 1e9 };
// Read what a person typed: 100m, 1e-3, 0.1 V, 100 mV, on. Returns {value} or {error}.
function parseValue(raw, m = {}) {
  let s = String(raw).trim().replace(/−/g, "-");
  if (!s) return { error: "type a value" };
  const opts = m.limits?.one_of;
  if (opts) {
    const hit = opts.find(o => String(o).toLowerCase() === s.toLowerCase());
    return hit !== undefined ? { value: hit } : { error: `one of ${opts.join(", ")}` };
  }
  const unit = m.unit || "";
  if (unit && s.toLowerCase().endsWith(unit.toLowerCase()) && s.length > unit.length) s = s.slice(0, -unit.length);
  s = s.replace(/\s+/g, "");
  const hit = /^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)([pnuµmkMG]?)$/.exec(s);
  const numeric = numericLimits(m.limits) || isNum(m.cache) || isNum(ST.values.get(m._key)?.v);
  if (!hit) return numeric ? { error: "not a number" } : { value: String(raw).trim() };
  const value = +(Number(hit[1]) * SI[hit[2]]).toPrecision(12);
  const l = m.limits;
  if (l && ((isNum(l.min) && value < l.min) || (isNum(l.max) && value > l.max))) return { error: `outside ${limitText(l, unit)}`, value };
  return { value };
}

// -- small UI pieces --------------------------------------------------------------

function toast(title, html = "", bad = false, ms = 5500) {
  const t = $("#toast");
  t.className = "toast on" + (bad ? " bad" : "");
  t.innerHTML = `<span class="x" onclick="this.parentNode.className='toast'">×</span><b>${esc(title)}</b>${html ? `<div class="d">${html}</div>` : ""}`;
  clearTimeout(toast.timer);
  if (ms) toast.timer = setTimeout(() => (t.className = "toast"), ms);
}

// a confirm: Enter or the button says yes, Esc or Cancel says no
function ask(title, text, yes, danger = false) {
  return new Promise((resolve) => {
    const d = $("#dialog");
    $("#dlg-t").textContent = title;
    $("#dlg-p").textContent = text;
    const ok = $("#dlg-yes");
    ok.textContent = yes;
    ok.className = "btn " + (danger ? "solid-danger" : "primary");
    d.className = "dialog on" + (danger ? " danger" : "");
    $("#scrim").classList.add("on");
    const close = (answer) => {
      d.className = "dialog"; $("#scrim").classList.remove("on");
      ask.open = null; resolve(answer);
    };
    ask.open = close;
    ok.onclick = () => close(true);
    $("#dlg-no").onclick = () => close(false);
    ok.focus();
  });
}

function setDark(on) {
  document.documentElement.classList.toggle("dark", on);
  localStorage.setItem("flex-dark", on ? "1" : "0");
  $("#logo").src = on ? "/logo-dark.svg" : "/logo.svg";
  route();  // plots are drawn in the theme's colours
}

// -- navigation -----------------------------------------------------------------

const NAV_OF = { inst: "bench", approve: "runs" };
let VIEWS = {};  // filled by the page scripts

function go(view, arg) {
  const hash = "#" + view + (arg ? "/" + encodeURIComponent(arg) : "");
  if (location.hash === hash) route(); else location.hash = hash;
}

function route() {
  const [view0, arg0] = location.hash.slice(1).split("/");
  const view = VIEWS[view0] ? view0 : "bench", arg = arg0 ? decodeURIComponent(arg0) : "";
  (ST.cleanup || []).forEach(f => f());
  ST.cleanup = [];
  ST.hooks = {};
  ST.view = view;
  document.querySelectorAll("#nav button").forEach(b => b.classList.toggle("on", b.dataset.v === (NAV_OF[view] || view)));
  const main = $("#main");
  Promise.resolve().then(() => VIEWS[view](main, arg)).catch((e) => {
    if (ST.view === view) main.innerHTML = `<div class="box"><p class="empty">${esc(e.message)}</p></div>`;
  });
}
window.addEventListener("hashchange", route);

// -- polling: this PC's state, the station, the runs ----------------------------------

const stationQuery = (keep) => {
  const q = [];
  if (ST.target) q.push(`host=${encodeURIComponent(ST.target.host)}`, `port=${ST.target.port}`);
  if (keep) q.push("keep=1");
  return q.length ? "?" + q.join("&") : "";
};

const shape = (s) => s?.ok ? JSON.stringify([s.address, Object.keys(s.instruments), Object.keys(s.failed || {}), Object.keys(s.released || {})]) : `down ${s?.address}`;

async function loadStation(keep = false) {
  let s;
  try { s = await api("/api/stations" + stationQuery(keep)); } catch (e) { s = { ok: false, error: e.message, address: "" }; }
  const changed = shape(s) !== shape(ST.station);
  if (s.ok && ST.station?.address !== s.address) { ST.values.clear(); ST.hist.clear(); ST.feed.length = 0; }
  ST.station = s;
  if (s.ok) for (const [name, inst] of Object.entries(s.instruments))
    for (const [p, m] of Object.entries(inst.parameters)) {
      m._key = `${name}.${p}`;
      if (m.cache !== null && m.cache !== undefined && !ST.values.has(m._key)) ST.values.set(m._key, { v: m.cache, ts: Date.now() / 1000, kind: "cache" });
    }
  updateBar();
  if (changed && ST.hooks.reshape) ST.hooks.reshape(); else ST.hooks.station?.();
  return s;
}

let runsSig = null;
async function loadApp() {
  try { ST.app = await api("/api/app"); } catch (e) { ST.app = null; }
  updateBar();
  // the runs list is the heavy one (it carries every run's result): ask for it again only when
  // the runner's state moved (a run started or ended, one is waiting), and every 30 s besides
  const sig = ST.app ? `${ST.app.runner}|${ST.app.run?.id || ""}|${ST.app.pending || 0}` : "";
  if (runsSig !== null && sig !== runsSig) loadRuns();
  runsSig = sig;
}

async function loadRuns() {
  try { ST.runs = await api("/api/runs"); ST.runsError = ""; } catch (e) { ST.runs = ST.runs || []; ST.runsError = e.message; }
  updateBar();
  ST.hooks.runs?.();
}

const ORIGIN = { mcp: "AI agent", cli: "flex run", "": "" };
const RUN_DOT = { pending: "warn", running: "run", done: "ok", failed: "bad", aborted: "warn", interrupted: "warn", rejected: "" };
const RUN_WORD = { pending: "waiting for approval", running: "running", done: "finished", failed: "failed", aborted: "aborted", interrupted: "interrupted", rejected: "rejected" };
const runName = (r) => r.name || r.entry || r.id;
const activeRun = () => ST.runs?.find(r => r.status === "running") || (ST.app?.run ? { ...ST.app.run, status: "running" } : null);
const pendingRuns = () => (ST.runs || []).filter(r => r.status === "pending");

function updateBar() {
  const s = ST.station;
  $("#b-station").textContent = s?.ok ? `station ${s.station}${s.local ? "" : " (remote)"}` : "no station";
  const inst = $("#b-inst");
  if (!s) inst.innerHTML = '<span class="dot"></span><span>connecting…</span>';
  else if (!s.ok) {
    inst.innerHTML = `<span class="dot bad"></span><span>station not reachable</span>`;
    inst.title = s.error || "";
  } else {
    const n = Object.keys(s.instruments).length, failed = Object.keys(s.failed || {});
    inst.innerHTML = `<span class="dot ${failed.length ? "warn" : "ok"}"></span><span>${failed.length ? `${n} of ${n + failed.length} instruments` : `${n} instrument${n === 1 ? "" : "s"}`}</span>`;
    inst.title = failed.length ? `Not connected: ${failed.join(", ")}` : "Every instrument connected";
  }
  const run = activeRun(), cell = $("#b-run");
  if (run) {
    const full = ST.runs?.find(r => r.id === run.id);
    cell.innerHTML = `<span class="dot run"></span><span class="name">${esc(runName(run))}</span><span class="n dim">${full ? span(Date.now() / 1000 - full.started) : "running"}</span>`;
    cell.title = `Run ${run.id} is running. Open the live view.`;
  } else {
    const last = (ST.runs || []).find(r => r.status !== "pending");
    cell.innerHTML = last
      ? `<span class="dot ${RUN_DOT[last.status] || ""}"></span><span class="name dim">no run · last: ${esc(runName(last))}, ${RUN_WORD[last.status] || last.status} ${whenText(last.finished || last.started)}</span>`
      : `<span class="dot"></span><span class="name dim">${ST.app?.runner === false ? "runner stopped" : "no run"}</span>`;
    cell.title = "Nothing is running. Open the live view of the last run.";
  }
  const pend = ST.app?.pending ?? pendingRuns().length;
  const need = $("#b-need");
  need.classList.toggle("hidden", !pend);
  need.innerHTML = `<b>${pend}</b>waiting for approval`;
  need.onclick = () => { const p = pendingRuns().at(-1); p ? go("approve", p.id) : go("runs"); };
  const badge = $("#nav-need");
  badge.classList.toggle("hidden", !pend);
  badge.textContent = pend;
}

// -- the event socket ---------------------------------------------------------------

const short = (v) => Array.isArray(v) ? `[${v.length} values]` : isNum(v) ? fmtParts(v)[0] : JSON.stringify(v);

function who(key, value) {
  if (ST.safeReport) return "make safe";
  const t = ST.mine.get(key);
  if (t && Date.now() - t.ms < 1500 && (value === undefined || String(t.value) === String(value))) return "you";
  const run = ST.station?.lease || (ST.station?.local && activeRun()?.id);
  return run ? `run ${String(run).slice(-4)}` : "other";
}

function note(ts, whoText, text, cls = "", inst = "") {
  ST.feed.unshift({ ts, who: whoText, text, cls, inst });
  ST.feed.length = Math.min(ST.feed.length, 200);
}

function onEvent(e) {
  if (e.address !== address()) return;
  const ts = e.ts || Date.now() / 1000;
  if (e.event === "parameter.update") {
    const key = e.parameter, v = e.value;
    ST.values.set(key, { v, ts, kind: e.kind });
    if (isNum(v)) {
      const h = ST.hist.get(key) || [];
      h.push(v);
      if (h.length > HIST) h.shift();
      ST.hist.set(key, h);
    }
    if (e.kind === "set") {
      ST.sets.push({ ts, key, value: v, unit: e.unit || "" });
      if (ST.sets.length > 5000) ST.sets.shift();
      note(ts, who(key, v), `${key} = ${fmtText(v, e.unit || "")}`, "", key.split(".")[0]);
    }
    paint(key);
  } else if (e.event === "instrument.call") {
    const args = [...(e.args || []).map(short), ...Object.entries(e.kwargs || {}).map(([k, v]) => `${k}=${short(v)}`)];
    ST.sets.push({ ts, key: `${e.instrument}.${e.method}()`, value: args.join(", "), unit: "", call: true });
    note(ts, who(`${e.instrument}.${e.method}`), `${e.instrument}.${e.method}(${args.join(", ")})${e.error ? `: ${e.error}` : ""}`, e.error ? "f-bad" : "", e.instrument);
  } else if (e.event === "instrument.safe") {
    note(ts, "safe", e.error ? `${e.instrument} not made safe: ${e.error}` : `${e.instrument} made safe`, e.error ? "f-bad" : "f-safe", e.instrument);
    ST.safeReport?.push(e);
  } else if (e.event === "instrument.released" || e.event === "instrument.acquired") {
    const released = e.event === "instrument.released";
    note(ts, "station", `${(e.names || [e.instrument]).join(", ")} ${released ? "released for another program" : "connected again"}`, "", e.instrument);
    loadStation(true);
  } else return;
  ST.hooks.event?.(e);
}

function connectEvents() {
  const ws = new WebSocket(`ws://${location.host}/ws/events`);
  ws.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch (err) { console.error(err); } };
  ws.onclose = () => setTimeout(connectEvents, 2000);
}

// Show a value wherever the page shows it: [data-v] text, [data-lim] needle, canvas[data-s] sparkline.
function paint(key, root = document) {
  const sel = CSS.escape(key), val = ST.values.get(key), m = meta(key);
  if (!m) return;
  root.querySelectorAll(`[data-v="${sel}"]`).forEach(el => {
    const html = fmtHtml(val?.v, m.unit);
    if (el.innerHTML !== html) {
      const first = !el.innerHTML;
      el.innerHTML = html;
      if (!first && root === document) { el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash"); }
    }
    el.title = val ? `read ${ago(val.ts)}` : "not read yet";
  });
  root.querySelectorAll(`[data-lim="${sel}"]`).forEach(el => {
    const l = m.limits, x = el.querySelector(".x"), v = val?.v;
    if (!isNum(v) || !numericLimits(l)) { x.style.display = "none"; return; }
    const f = (v - l.min) / (l.max - l.min);
    x.style.display = "block";
    x.style.left = Math.max(0, Math.min(1, f)) * 100 + "%";
    el.classList.toggle("out", f < 0 || f > 1);
  });
  root.querySelectorAll(`canvas[data-s="${sel}"]`).forEach(c => {
    if (Array.isArray(val?.v)) spark(c, val.v.filter(isNum), TAB10[0]); else spark(c, ST.hist.get(key));
  });
}
const paintAll = (root = document) => {
  const keys = new Set([...root.querySelectorAll("[data-v],[data-lim],canvas[data-s]")].map(e => e.dataset.v || e.dataset.lim || e.dataset.s));
  keys.forEach(k => paint(k, root));
};

// -- writing a parameter ------------------------------------------------------------

// Set, then read back when the parameter can be read. Throws with the station's own words.
async function writeParam(key, value) {
  const i = key.indexOf("."), instrument = key.slice(0, i), parameter = key.slice(i + 1);
  ST.mine.set(key, { ms: Date.now(), value });
  try { await post("/api/stations/set", { address: address(), instrument, parameter, value }); }
  catch (e) { ST.mine.delete(key); throw e; }
  ST.mine.set(key, { ms: Date.now(), value, ok: true });
  if (!meta(key)?.gettable) return { sent: true };
  const r = await post("/api/stations/get", { address: address(), instrument, parameter });
  return { sent: true, back: r.value };
}

// -- Make safe -------------------------------------------------------------------------

async function makeSafe() {
  if (ask.open) return ask.open(true);  // F9 twice: the second one confirms
  const s = ST.station;
  if (!s?.ok) return toast("No station to make safe", esc(s?.error || "The station is not reachable."), true);
  if (!await ask("Make the bench safe?", "Every instrument goes to its safe state now. This works during a run and does not stop it.", "Make safe", true)) return;
  ST.safeReport = [];
  const at = hhmmss(Date.now() / 1000);
  try {
    const r = await post("/api/stations/safe", { address: s.address });
    note(Date.now() / 1000, "you", `make safe: ${r.instruments.length} instruments`, "f-safe");
    ST.hooks.event?.({ event: "instrument.safe" });
    setTimeout(() => {
      const got = new Map((ST.safeReport || []).map(e => [e.instrument, e]));
      ST.safeReport = null;
      const lines = r.instruments.map(n => {
        const e = got.get(n);
        return !e ? `${esc(n)}: asked` : e.error ? `<span class="bad-t">${esc(n)}: ${esc(e.error)}</span>` : `${esc(n)}: safe ✓`;
      });
      Object.keys(s.failed || {}).forEach(n => lines.push(`<span class="bad-t">${esc(n)}: not connected, skipped</span>`));
      const run = activeRun();
      toast(`Bench made safe at ${at}`, lines.join("<br>") + (run ? `<br><span class="dim">Run ${esc(runName(run))} keeps going; abort it from the live view if it should stop.</span>` : ""), true, 12000);
    }, 1500);
  } catch (e) { ST.safeReport = null; toast("Make safe failed", esc(e.message), true, 0); }
}

// -- the command line (Ctrl K) --------------------------------------------------------------

const pal = { open: false, sel: 0, hits: [] };

function commands() {
  const out = [];
  const s = ST.station;
  if (s?.ok) for (const [name, inst] of Object.entries(s.instruments)) {
    for (const [p, m] of Object.entries(inst.parameters)) {
      if (!m.settable || inst.part_of) continue;
      const v = ST.values.get(`${name}.${p}`);
      out.push({ name: `${name}.${p}`, kind: "set", m, hint: `${v ? "now " + fmtText(v.v, m.unit) : "set"}${m.limits ? " · " + limitText(m.limits, m.unit) : ""}` });
    }
  }
  pendingRuns().forEach(r => out.push({ name: `review ${runName(r)}`, kind: "go", to: ["approve", r.id], hint: "waiting for approval" }));
  out.push({ name: "make safe", kind: "safe", hint: "every instrument to its safe state" });
  [["open bench", "bench"], ["open live", "live"], ["open runs", "runs"], ["open apps", "apps"], ["open logbook", "log"], ["open setup", "setup"]]
    .forEach(([n, v]) => out.push({ name: n, kind: "go", to: [v], hint: "" }));
  if (s?.ok) Object.keys(s.instruments).forEach(n => out.push({ name: `open ${n}`, kind: "go", to: ["inst", n], hint: "instrument panel" }));
  return out;
}

function openPalette() {
  pal.open = true; pal.sel = 0;
  $("#scrim").classList.add("on"); $("#palette").classList.add("on");
  $("#pal-in").value = "";
  renderPalette();
  $("#pal-in").focus();
}
function closePalette() { pal.open = false; $("#scrim").classList.remove("on"); $("#palette").classList.remove("on"); }

function renderPalette() {
  const q = $("#pal-in").value.trim().toLowerCase(), first = q.split(/\s+/)[0];
  const all = commands();
  pal.hits = !q ? all : all.filter(c => c.kind === "set" ? c.name.toLowerCase().includes(first) : c.name.includes(q));
  pal.sel = Math.min(pal.sel, Math.max(0, pal.hits.length - 1));
  $("#pal-opts").innerHTML = pal.hits.map((c, i) => `<div class="o ${i === pal.sel ? "on" : ""}" data-i="${i}"><code>${esc(c.name)}</code><span class="h">${esc(c.hint)}</span></div>`).join("")
    || '<div class="o faint">no match</div>';
}

async function runPalette() {
  const c = pal.hits[pal.sel];
  if (!c) return;
  const raw = $("#pal-in").value.trim(), rest = raw.includes(" ") ? raw.slice(raw.indexOf(" ") + 1).trim() : "";
  if (c.kind === "set" && !rest) { $("#pal-in").value = c.name + " "; renderPalette(); return; }
  closePalette();
  if (c.kind === "go") return go(...c.to);
  if (c.kind === "safe") return makeSafe();
  const parsed = parseValue(rest, c.m);
  if (parsed.error) return toast(`${c.name}: not sent`, esc(parsed.error), true);
  try {
    const r = await writeParam(c.name, parsed.value);
    toast(`${c.name} = ${fmtText(parsed.value, c.m.unit)}`, r.back !== undefined ? `Sent. Read back ${esc(fmtText(r.back, c.m.unit))}.` : "Sent.");
  } catch (e) { toast(`${c.name}: refused`, esc(e.message), true, 9000); }
}

$("#pal-in").addEventListener("input", () => { pal.sel = 0; renderPalette(); });
$("#pal-in").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { pal.sel = Math.min(pal.sel + 1, pal.hits.length - 1); renderPalette(); e.preventDefault(); }
  else if (e.key === "ArrowUp") { pal.sel = Math.max(pal.sel - 1, 0); renderPalette(); e.preventDefault(); }
  else if (e.key === "Tab") { const c = pal.hits[pal.sel]; if (c?.kind === "set") { $("#pal-in").value = c.name + " "; renderPalette(); } e.preventDefault(); }
  else if (e.key === "Enter") { e.preventDefault(); runPalette(); }
});
$("#pal-opts").addEventListener("click", (e) => { const o = e.target.closest(".o[data-i]"); if (o) { pal.sel = +o.dataset.i; runPalette(); } });
$("#scrim").addEventListener("click", () => { if (ask.open) ask.open(false); else closePalette(); });

// -- keys ---------------------------------------------------------------------------------

document.addEventListener("keydown", (e) => {
  if (e.key === "F9") { e.preventDefault(); makeSafe(); return; }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); pal.open ? closePalette() : openPalette(); return; }
  if (e.key === "Escape") { if (ask.open) ask.open(false); else if (pal.open) closePalette(); return; }
  if (ask.open) { if (e.key === "Enter" && document.activeElement?.id !== "dlg-no") { e.preventDefault(); ask.open(true); } return; }
  if (pal.open || e.ctrlKey || e.metaKey || e.altKey) return;
  const tag = document.activeElement?.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
  ST.hooks.key?.(e);
});

// -- start --------------------------------------------------------------------------------

async function start() {
  const dark = document.documentElement.classList.contains("dark");
  $("#dark").checked = dark;
  $("#logo").src = dark ? "/logo-dark.svg" : "/logo.svg";
  document.querySelectorAll("#nav button").forEach(b => (b.onclick = () => go(b.dataset.v)));
  setInterval(() => { $("#clock").textContent = new Date().toLocaleTimeString([], { hour12: false }); }, 500);
  connectEvents();
  await Promise.all([loadApp(), loadStation(), loadRuns()]);
  route();
  setInterval(loadApp, 2000);
  setInterval(loadRuns, 30000);
  setInterval(() => loadStation(true), 4000);
  setInterval(() => { updateBar(); ST.hooks.tick?.(); }, 1000);
  window.addEventListener("resize", () => ST.hooks.resize?.());
}
