// The live plot of a run's measurement: its rows as the script records them (flex.livefeed),
// fetched a batch at a time. The plot is chosen from the columns, nothing is configured:
// a Scan's axes (outer first) and measured columns, or a plain measurement's columns.
"use strict";

const meas = { limOpen: false, run: "", list: [], id: "", follow: true, rows: [], first: 0, mode: "traces", y: "", x: "", cut: -1, hover: null, drawn: null, bar: "" };
const enc = encodeURIComponent;

function measReset(run) {
  Object.assign(meas, { run, list: [], id: "", follow: true, rows: [], first: 0, cut: -1, hover: null, drawn: null, bar: "", x: "" });
}

const measCurrent = () => meas.list.find(m => m.id === meas.id) || null;

// Fetch the rows not seen yet; true when something changed
async function measPoll(run) {
  if (meas.run !== run) measReset(run);
  let changed = false;
  for (let round = 0; round < 10; round++) {
    const since = meas.first + meas.rows.length;
    const d = await api(`/api/runs/${enc(run)}/data?measurement=${enc(meas.follow ? "" : meas.id)}&since=${since}&limit=20000`);
    if (meas.run !== run) return false;
    const before = JSON.stringify(meas.list.map(m => [m.id, m.count, m.ended]));
    meas.list = d.measurements || [];
    if (JSON.stringify(meas.list.map(m => [m.id, m.count, m.ended])) !== before) changed = true;
    if (!d.id) return changed;
    if (d.id !== meas.id) {  // a new measurement: start over from its first row
      const fresh = !meas.id;
      Object.assign(meas, { id: d.id, rows: [], first: 0, cut: -1, drawn: null, bar: "", x: "" });
      changed = true;
      if (since > 0 || !fresh) continue;
    }
    if (d.start !== meas.first + meas.rows.length) { meas.rows = []; meas.first = d.start; }  // the runner let old rows go
    if (d.rows.length) { meas.rows.push(...d.rows); changed = true; }
    if (d.rows.length < 20000) break;
  }
  return changed;
}

// progress of a measurement whose axes say how many values they take
function measProgress(m) {
  const axes = (m?.columns || []).filter(c => c.role === "axis");
  if (!axes.length || axes.some(a => !a.count)) return null;
  const total = axes.reduce((n, a) => n * a.count, 1);
  return { done: Math.min(m.count, total), total };
}

function etaText(m, p) {
  if (!p || !m.started) return "";
  if (m.ended) return m.aborted ? "stopped" : "finished";
  if (!p.done) return "starting";
  const el = Date.now() / 1000 - m.started, left = el / p.done * (p.total - p.done);
  return left > 90 ? `about ${Math.round(left / 60)} min left` : `about ${Math.max(5, Math.round(left / 5) * 5)} s left`;
}

// what is plotted, from the columns
function measPlan(m) {
  const cols = m.columns, axes = cols.filter(c => c.role === "axis");
  const measured = cols.filter(c => c.role === "measured");
  const idx = (c) => cols.indexOf(c);
  if (axes.length >= 2) {
    const outer = axes[axes.length - 2], inner = axes[axes.length - 1];
    const ys = measured.length ? measured : cols.filter(c => c.role !== "axis");
    return { kind: "grid", outer, inner, fixed: axes.slice(0, -2), ys: ys.length ? ys : [inner], idx };
  }
  if (axes.length === 1) {
    const ys = measured.length ? measured : cols.filter(c => c !== axes[0]);
    return { kind: "line", x: axes[0], ys: ys.length ? ys : [axes[0]], idx };
  }
  // no axes: any column against any other, the first one as x unless picked
  const x = cols.find(c => c.name === meas.x) || cols[0];
  const ys = cols.filter(c => c !== x);
  return { kind: "points", x, xs: cols, ys: ys.length ? ys : [x], idx };
}

const yKey = () => `flex-live-y:${runName(live.rec || {}) || "run"}`;
const xKey = () => `flex-live-x:${runName(live.rec || {}) || "run"}`;

// what the plot's x and y are in the current mode
function axesOf(plan, yc) {
  if (plan.kind !== "grid") return { x: plan.x, y: yc };
  if (meas.mode === "map") return { x: plan.inner, y: plan.outer };
  if (meas.mode === "cut") return { x: plan.outer, y: yc };
  return { x: plan.inner, y: yc };
}

// set axis limits, per script and per pair of columns: [lo, hi] in the column's unit, null = automatic
const limKey = (ax) => `flex-live-lim:${runName(live.rec || {}) || "run"}:${meas.mode}:${ax.x.name}:${ax.y.name}`;
function getLim(ax) {
  try { const l = JSON.parse(localStorage.getItem(limKey(ax))); if (l?.x && l?.y) return l; } catch (e) { /* none kept */ }
  return { x: [null, null], y: [null, null] };
}
const limSet = (l) => [...l.x, ...l.y].some(v => v !== null);

function limRow(ax) {
  const l = getLim(ax);
  const box = (a, i) => `<input class="lim-in" data-a="${a}" data-i="${i}" value="${l[a][i] === null ? "" : esc(fmtText(l[a][i], "").trim())}" placeholder="auto" spellcheck="false">`;
  const unit = (c) => c.unit ? ` ${esc(c.unit)}` : "";
  return `<span><b>x</b> ${box("x", 0)} to ${box("x", 1)}${unit(ax.x)}</span><span><b>y</b> ${box("y", 0)} to ${box("y", 1)}${unit(ax.y)}</span>
    <button class="btn small" id="m-auto">Automatic</button><span class="faint">blank is automatic · 100m, 1e-3 and 2 k work · kept for this script</span>`;
}

function bindLim(ax) {
  for (const el of document.querySelectorAll(".lim-in")) {
    el.addEventListener("change", () => {
      const l = getLim(ax), a = el.dataset.a, i = +el.dataset.i, text = el.value.trim();
      let v = null;
      if (text) {
        const p = parseValue(text, { unit: ax[a].unit, limits: { min: -Infinity, max: Infinity } });
        if (typeof p.value !== "number" || p.error) { el.classList.add("bad"); return; }
        v = p.value;
      }
      el.classList.remove("bad");
      l[a][i] = v;
      if (limSet(l)) localStorage.setItem(limKey(ax), JSON.stringify(l)); else localStorage.removeItem(limKey(ax));
      meas.bar = ""; measDraw();
    });
    el.addEventListener("keydown", (e) => { if (e.key === "Enter") el.blur(); });
  }
  $("#m-auto")?.addEventListener("click", () => { localStorage.removeItem(limKey(ax)); meas.bar = ""; measDraw(); });
}

function measBox() {
  meas.bar = "";  // a fresh box: its toolbar is built again
  return `<div class="box" id="meas"><h2 id="m-title">Measurement<span class="r" id="m-count"></span></h2>
    <div class="tbar" id="m-bar"></div><div class="tbar lims" id="m-lim" style="display:none"></div><canvas class="plot" id="mplot" style="height:380px"></canvas><div class="why" id="m-why"></div></div>`;
}

// the toolbar, rebuilt only when what it offers changes
function measBar(m, plan) {
  if (plan.xs && !meas.x) {  // the kept choice of x, once per measurement
    const kept = localStorage.getItem(xKey());
    if (plan.xs.some(c => c.name === kept) && kept !== plan.x.name) { meas.x = kept; plan = measPlan(m); }
    else meas.x = plan.x.name;
  }
  const ys = plan.ys.map(c => c.name);
  if (!ys.includes(meas.y)) { const kept = localStorage.getItem(yKey()); meas.y = ys.includes(kept) ? kept : ys[0]; }
  const grid = plan.kind === "grid";
  if (!grid) meas.mode = "line";
  else if (meas.mode === "line") meas.mode = "traces";
  const innerVals = grid ? (plan.inner.values || [...new Set(meas.rows.map(r => r[plan.idx(plan.inner)]))].filter(Number.isFinite).sort((a, b) => a - b)) : [];
  if (grid && (meas.cut < 0 || meas.cut >= innerVals.length)) meas.cut = Math.floor(innerVals.length / 2);
  innerVals.plan = plan;
  const ax = axesOf(plan, plan.ys.find(c => c.name === meas.y) || plan.ys[0]), lim = getLim(ax);
  const key = JSON.stringify([m.id, meas.list.length, ys, meas.mode, meas.x, meas.y, innerVals.length, meas.follow, meas.limOpen, limKey(ax), lim]);
  if (key === meas.bar) return innerVals;
  meas.bar = key;
  const pick = meas.list.length > 1 ? `<label>measurement <select id="m-sel">${meas.list.map((x, i) => `<option value="${esc(x.id)}" ${x.id === m.id ? "selected" : ""}>${i + 1}. ${esc(x.name || x.id)}</option>`).join("")}</select></label>` : "";
  const tabs = grid ? `<div class="tabs" id="m-mode">${["traces", "map", "cut"].map(t => `<button data-m="${t}" class="${t === meas.mode ? "on" : ""}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</div>` : "";
  const xsel = plan.xs ? `<label>x <select id="m-x">${plan.xs.map(c => `<option value="${esc(c.name)}" ${c.name === plan.x.name ? "selected" : ""}>${esc(label(c.name, c.unit))}</option>`).join("")}</select></label>` : "";
  const ysel = `<label>y <select id="m-y">${plan.ys.map(c => `<option value="${esc(c.name)}" ${c.name === meas.y ? "selected" : ""}>${esc(label(c.name, c.unit))}</option>`).join("")}</select></label>`;
  const cut = grid && meas.mode === "cut" ? `<label>at ${esc(plan.inner.name)} <select id="m-cut">${innerVals.map((v, i) => `<option value="${i}" ${i === meas.cut ? "selected" : ""}>${esc(fmtText(v, plan.inner.unit))}</option>`).join("")}</select></label>` : "";
  const axes = `<button class="btn small${meas.limOpen || limSet(lim) ? " on" : ""}" id="m-axes" title="Set the axis limits">Axes${limSet(lim) ? " · set" : ""}</button>`;
  $("#m-bar").innerHTML = `${pick}${tabs}${xsel}${ysel}${cut}${axes}<span class="readout" id="m-read">hover the plot to read values</span>`;
  const row = $("#m-lim");
  row.style.display = meas.limOpen ? "" : "none";
  row.innerHTML = meas.limOpen ? limRow(ax) : "";
  if (meas.limOpen) bindLim(ax);
  $("#m-axes").addEventListener("click", () => { meas.limOpen = !meas.limOpen; meas.bar = ""; measDraw(); if (meas.limOpen) $(".lim-in")?.focus(); });
  $("#m-sel")?.addEventListener("change", (e) => { const last = meas.list.at(-1)?.id; meas.follow = e.target.value === last; meas.id = ""; meas.rows = []; meas.first = 0; measPollAndDraw(e.target.value); });
  $("#m-mode")?.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { meas.mode = b.dataset.m; measDraw(); } });
  $("#m-x")?.addEventListener("change", (e) => { meas.x = e.target.value; localStorage.setItem(xKey(), meas.x); measDraw(); });
  $("#m-y").addEventListener("change", (e) => { meas.y = e.target.value; localStorage.setItem(yKey(), meas.y); measDraw(); });
  $("#m-cut")?.addEventListener("change", (e) => { meas.cut = +e.target.value; measDraw(); });
  return innerVals;
}

async function measPollAndDraw(id) {
  if (id) { meas.id = id; meas.follow = false; }
  try { await measPoll(meas.run); } catch (e) { /* shown on the next tick */ }
  measDraw();
}

function measDraw() {
  const box = $("#meas");
  if (!box) return;
  const m = measCurrent(), running = live.rec?.status === "running";
  measHeader(m);
  if (!m) {
    $("#m-bar").innerHTML = "";
    $("#mplot").style.display = "none";
    $("#m-count").textContent = "";
    $("#m-why").innerHTML = running
      ? "No measurement yet. When the script records one (<code>exp.measurement(...)</code> or a <code>Scan</code>), it plots here row by row. Until then the station timeline shows what the run does."
      : "This run recorded no measurement here. The station timeline shows what it did; arrays the script returned are plotted below.";
    return;
  }
  $("#mplot").style.display = "";
  const innerVals = measBar(m, measPlan(m)), plan = innerVals.plan;
  const p = measProgress(m);
  $("#m-title").firstChild.nodeValue = `Measurement ${m.name ? `“${m.name}”` : ""} `;
  $("#m-count").textContent = `${m.count.toLocaleString()} rows${p ? ` of ${p.total.toLocaleString()}` : ""}${m.dropped ? ` · ${m.dropped} not shown` : ""}${m.ended ? (m.aborted ? " · stopped" : " · finished") : " · recording"}`;
  const yc = plan.ys.find(c => c.name === meas.y) || plan.ys[0], yi = plan.idx(yc), c = $("#mplot");
  const ax = axesOf(plan, yc), lim = getLim(ax);
  // a scan's axis spans its declared values from the start, not just the points so far
  const full = (col) => (col.values ? extent(col.values) : null);
  const xlim = lim.x[0] === null && lim.x[1] === null && ax.x.values ? full(ax.x) : lim.x;
  const L = { xlim, ylim: lim.y };
  let why = "";
  if (plan.kind === "grid") {
    const oi = plan.idx(plan.outer), ii = plan.idx(plan.inner);
    let rows = meas.rows;
    if (plan.fixed.length && rows.length) {  // more than two axes: the slice the scan is in now
      const last = rows.at(-1);
      rows = rows.filter(r => plan.fixed.every(a => r[plan.idx(a)] === last[plan.idx(a)]));
    }
    const ovals = plan.outer.values || [...new Set(rows.map(r => r[oi]))];
    const crange = extent(ovals);
    if (meas.mode === "traces") {
      const groups = [];
      for (const r of rows) {
        let g = groups.at(-1);
        if (!g || g.c !== r[oi]) { g = { c: r[oi], x: [], y: [] }; groups.push(g); }
        g.x.push(r[ii]); g.y.push(r[yi]);
      }
      meas.drawn = groups.length ? tracesPlot(c, { ...L, groups, crange, live: !m.ended, xname: plan.inner.name, xunit: plan.inner.unit, yname: yc.name, yunit: yc.unit, cname: plan.outer.name, cunit: plan.outer.unit }) : null;
      why = `<b>x</b> is the inner axis of the scan (${esc(plan.inner.name)}), <b>one trace per value of the outer axis</b> (${esc(plan.outer.name)}, coloured by the bar), <b>y</b> is ${esc(yc.name)}. Nothing was configured: it comes from the columns the script declared.`;
    } else if (meas.mode === "map") {
      const ivals = plan.inner.values || innerVals;
      meas.drawn = rows.length ? mapPlot(c, { ...L, xlim: lim.x, pts: rows.map(r => [r[ii], r[oi], r[yi]]), xrange: extent(ivals), yrange: crange, nx: ivals.length, ny: ovals.length,
        xname: plan.inner.name, xunit: plan.inner.unit, yname: plan.outer.name, yunit: plan.outer.unit, vname: yc.name, vunit: yc.unit }) : null;
      why = `The same rows as a map: ${esc(plan.inner.name)} across, ${esc(plan.outer.name)} up, ${esc(yc.name)} as colour. Points not measured yet stay blank. A quantity that changes sign gets a diverging scale.`;
    } else {
      const at = innerVals[meas.cut];
      const pts = rows.filter(r => r[ii] === at);
      meas.drawn = pts.length ? linePlot(c, [{ x: pts.map(r => r[oi]), y: pts.map(r => r[yi]), name: yc.name }], { ...L, xname: plan.outer.name, xunit: plan.outer.unit, yname: `${yc.name} at ${plan.inner.name} = ${fmtText(at, plan.inner.unit)}`, yunit: yc.unit }) : null;
      why = `A cut through the map along the outer axis: how ${esc(yc.name)} depends on ${esc(plan.outer.name)} at one value of ${esc(plan.inner.name)}. It grows by one point per outer step.`;
    }
    if (plan.fixed.length) why += ` More than two axes: showing the slice the scan is in now (${plan.fixed.map(a => esc(a.name)).join(", ")} at the latest value).`;
  } else {
    const xi = plan.idx(plan.x);
    meas.drawn = meas.rows.length ? linePlot(c, [{ x: meas.rows.map(r => r[xi]), y: meas.rows.map(r => r[yi]), name: yc.name }], { ...L, xname: plan.x.name, xunit: plan.x.unit, yname: yc.name, yunit: yc.unit }) : null;
    why = plan.kind === "line"
      ? `<b>x</b> is the scan's axis (${esc(plan.x.name)}), <b>y</b> is ${esc(yc.name)}.`
      : `A measurement without declared axes: any column against any other, joined in the order they were recorded. <b>x</b> is ${esc(plan.x.name)}, <b>y</b> ${esc(yc.name)}; pick others above.`;
  }
  if (!meas.drawn) { const g = surface(c); if (g) { g.x.fillStyle = cssVar("--faint"); g.x.font = `12px ${cssVar("--ui")}`; g.x.fillText(m.count ? "Nothing to show for this choice yet." : "Waiting for the first row…", 70, 40); } }
  $("#m-why").innerHTML = why + ` Your choice of ${plan.xs ? "x and y is" : "y is"} kept for this script.`;
  measCrosshair();
}

function measCrosshair() {
  const d = meas.drawn, h = meas.hover, c = $("#mplot");
  if (!d || !h || !d.f.inside(...h)) return;
  const x = c.getContext("2d");
  x.save();
  x.setTransform(devicePixelRatio || 1, 0, 0, devicePixelRatio || 1, 0, 0);
  x.strokeStyle = cssVar("--faint"); x.setLineDash([3, 3]); x.beginPath();
  x.moveTo(h[0], d.f.P.t); x.lineTo(h[0], d.f.P.t + d.f.Hh); x.moveTo(d.f.P.l, h[1]); x.lineTo(d.f.P.l + d.f.W, h[1]); x.stroke();
  x.restore();
  const read = $("#m-read");
  if (read) read.textContent = `x = ${fmtText(d.f.ix(h[0]) * d.sx.k, "")} ${d.sx.unit}   y = ${fmtText(d.f.iy(h[1]) * d.sy.k, "")} ${d.sy.unit}`;
}

// progress in the live view's header
function measHeader(m) {
  const el = $("#m-prog");
  if (!el) return;
  const p = measProgress(m);
  if (!p) { el.innerHTML = ""; return; }
  el.innerHTML = `<div class="bigmeter"><i style="width:${p.done / p.total * 100}%"></i></div>
    <div class="prog-t"><span>point ${p.done.toLocaleString()} of ${p.total.toLocaleString()}${m.name ? ` · ${esc(m.name)}` : ""}</span><span>${etaText(m, p)}</span></div>`;
}

function measBind() {
  const c = $("#mplot");
  if (!c) return;
  c.addEventListener("mousemove", (e) => { const r = c.getBoundingClientRect(); meas.hover = [e.clientX - r.left, e.clientY - r.top]; measDraw(); });
  c.addEventListener("mouseleave", () => { meas.hover = null; const read = $("#m-read"); if (read) read.textContent = "hover the plot to read values"; measDraw(); });
}
