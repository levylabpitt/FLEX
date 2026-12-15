// Runs (grouped by what you need to do), the approval page, and the live view of a run.
"use strict";

const GROUPS = [
  ["Needs you", (r) => r.status === "pending"],
  ["Running", (r) => r.status === "running"],
  ["Finished", (r) => r.status === "done"],
  ["Failed or stopped", (r) => !["pending", "running", "done"].includes(r.status)],
];

// the numeric arrays a run returned, for plots
function resultSeries(result) {
  if (!result || typeof result !== "object" || Array.isArray(result)) return [];
  return Object.entries(result).filter(([, v]) => Array.isArray(v) && v.length > 1 && v.every(isNum));
}

function took(r) {
  if (r.status === "pending") return "–";
  return span((r.finished || Date.now() / 1000) - r.started);
}

const thumbs = new Map();  // run id -> its result series, fetched once for a finished run
function drawThumb(c, id) {
  const series = thumbs.get(id);
  if (!series?.length) return;
  const [, y] = series.length > 1 ? series[1] : series[0];
  spark(c, y, TAB10[0]);
}

VIEWS.runs = async (main) => {
  main.innerHTML = `<div class="head"><h1>Runs</h1><span class="dim">Scripts handed to this PC's runner: waiting, running and recent. Older experiments are in the Logbook.</span></div><div class="box" id="runs-list"></div>`;
  const render = () => {
    const box = $("#runs-list");
    if (!box) return;
    if (ST.runsError && !ST.runs?.length) { box.innerHTML = `<p class="empty">${esc(ST.runsError)}</p>`; return; }
    const runs = ST.runs || [];
    if (!runs.length) { box.innerHTML = '<p class="empty">No runs yet. Submit one with <code>flex run script.py</code>.</p>'; return; }
    const rows = GROUPS.map(([title, test]) => {
      const list = runs.filter(test);
      if (!list.length) return "";
      return `<tr class="group"><td colspan="6">${title} · ${list.length}</td></tr>` + list.map(r => {
        const target = r.status === "pending" ? `go('approve','${esc(r.id)}')` : `go('live','${esc(r.id)}')`;
        const res = r.status === "pending" ? `<button class="btn small" onclick="event.stopPropagation();${target}">Review</button>`
          : r.error ? `<span class="dim" style="font-size:12.5px">${esc(String(r.error).split("\n").pop().slice(0, 90))}</span>`
          : `<canvas class="thumb" data-thumb="${esc(r.id)}"></canvas>`;
        return `<tr class="click" onclick="${target}" ${r.status === "pending" ? 'style="background:var(--warn-bg)"' : ""}>
          <td style="width:20px"><span class="dot ${RUN_DOT[r.status] || ""}"></span></td>
          <td><b>${esc(runName(r))}</b><div class="faint" style="font-size:12px">${esc(r.id)} · ${RUN_WORD[r.status] || esc(r.status)}</div></td>
          <td>${esc(ORIGIN[r.origin || ""] ?? r.origin)}</td><td class="num">${whenText(r.started)}</td><td class="num">${took(r)}</td><td>${res}</td></tr>`;
      }).join("");
    }).join("");
    box.innerHTML = `<table><thead><tr><th></th><th>run</th><th>from</th><th class="num">started</th><th class="num">took</th><th>result</th></tr></thead><tbody>${rows}</tbody></table>`
      + (ST.runsError ? `<div class="why bad-t">${esc(ST.runsError)}</div>` : "");
    box.querySelectorAll("canvas[data-thumb]").forEach(c => {
      const id = c.dataset.thumb;
      if (thumbs.has(id)) return drawThumb(c, id);
      thumbs.set(id, []);
      api(`/api/runs/${encodeURIComponent(id)}?since=999999`).then(r => { thumbs.set(id, resultSeries(r.result)); const el = $(`canvas[data-thumb="${CSS.escape(id)}"]`); if (el) drawThumb(el, id); }).catch(() => {});
    });
  };
  render();
  ST.hooks.runs = render;
  ST.hooks.resize = render;
};

// -- the approval page --------------------------------------------------------------------

const PY_KW = new Set("and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield None True False".split(" "));

// Python, coloured: keywords, strings, numbers, comments
function highlightPy(line) {
  const re = /(#.*$)|("""|'''|"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?)|(\b\d+(?:\.\d*)?(?:[eE][+-]?\d+)?\b)|([A-Za-z_]\w*)/g;
  let out = "", last = 0, m;
  while ((m = re.exec(line))) {
    out += esc(line.slice(last, m.index));
    const [t] = m;
    out += m[1] ? `<span class="cm">${esc(t)}</span>` : m[2] ? `<span class="st">${esc(t)}</span>` : m[3] ? `<span class="nu">${esc(t)}</span>`
      : PY_KW.has(t) ? `<span class="kw">${t}</span>` : esc(t);
    last = re.lastIndex;
  }
  return out + esc(line.slice(last));
}

// Does this line write to an instrument? `x.voltage = 1`, `x.voltage(1)`, `x.voltage.set(1)`, `x.ramp(…)`,
// where the name is a parameter or a writing operation of this station. A simple reading, not an analysis.
function writerTest() {
  const params = new Set(), ops = new Set();
  for (const inst of Object.values(ST.station?.instruments || {})) {
    Object.entries(inst.parameters).forEach(([p, m]) => m.settable && params.add(p.split(".").pop()));
    Object.entries(inst.methods || {}).forEach(([op, d]) => !d.read && op !== "add_sim_parameter" && ops.add(op));
  }
  const names = [...params].map(n => n.replace(/\W/g, "")).filter(Boolean).join("|") || "$^";
  const opNames = [...ops].map(n => n.replace(/\W/g, "")).filter(Boolean).join("|") || "$^";
  const assign = new RegExp(`\\.(?:${names})\\s*=(?!=)`), call = new RegExp(`\\.(?:${names})\\s*\\(\\s*[^)\\s]`),
    viaSet = new RegExp(`\\.(?:${names})\\.set\\s*\\(`), op = new RegExp(`\\.(?:${opNames})\\s*\\(`), safe = /\.safe\s*\(/;
  return (line) => {
    const code = line.replace(/#.*$/, "");
    return assign.test(code) || call.test(code) || viaSet.test(code) || op.test(code) || safe.test(code);
  };
}

// a copy button for a script box; the text is the run's, looked up when clicked
const COPY_ICON = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="5.5" y="5.5" width="8" height="9" rx="1"/><path d="M3.5 10.5h-1a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h7a1 1 0 0 1 1 1v1"/></svg>';
const copyButton = (runId) => `<button class="btn small copy" title="Copy the script" onclick="copyScript(this, '${esc(runId)}')">${COPY_ICON} Copy</button>`;

// the clipboard API exists only on https and localhost; from another PC over http, the old way
async function copyText(text) {
  try { if (navigator.clipboard) return await navigator.clipboard.writeText(text); } catch (e) { /* the old way below */ }
  const t = document.createElement("textarea");
  t.value = text; t.setAttribute("readonly", ""); t.style.cssText = "position:fixed;left:-9999px;top:0";
  document.body.appendChild(t); t.select();
  const ok = document.execCommand("copy");
  t.remove();
  if (!ok) throw new Error("the browser refused; select the script and press Ctrl C");
}

async function copyScript(btn, runId) {
  const r = live.rec?.id === runId ? live.rec : ST.runs?.find(x => x.id === runId);
  let text = r?.script;
  try {
    if (!text) text = (await api(`/api/runs/${encodeURIComponent(runId)}?since=999999`)).script || "";
    await copyText(text);
    btn.innerHTML = `${COPY_ICON} Copied`;
    setTimeout(() => { btn.innerHTML = `${COPY_ICON} Copy`; }, 1500);
  } catch (e) {
    toast("Could not copy", esc(e.message || String(e)), true);
  }
}

function scriptHtml(source) {
  const writes = writerTest();
  return source.split(/\r?\n/).map((l, i) => `<span class="l${writes(l) ? " wr" : ""}"><i>${i + 1}</i>${highlightPy(l)}</span>`).join("");
}

async function decide(id, approve) {
  try {
    if (approve) { await post(`/api/runs/${encodeURIComponent(id)}/approve`); toast("Approved", "The run has started."); }
    else { await post(`/api/runs/${encodeURIComponent(id)}/reject`, { reason: "rejected in the dashboard" }); toast("Rejected", "It will not run. Whoever submitted it is told."); }
    await Promise.all([loadRuns(), loadApp()]);
    approve ? go("live", id) : go("runs");
  } catch (e) { toast(approve ? "Could not approve" : "Could not reject", esc(e.message), true, 9000); }
}

VIEWS.approve = async (main, id) => {
  const r = await api(`/api/runs/${encodeURIComponent(id)}`);
  if (ST.view !== "approve") return;
  if (r.status !== "pending") { go("live", id); return; }
  const lines = (r.script || "").split(/\r?\n/), writes = writerTest(), nw = lines.filter(writes).length;
  const params = Object.entries(r.params || {});
  const busy = activeRun();
  main.innerHTML = `<div class="ask">
      <div><div class="who">${esc(ORIGIN[r.origin || ""] || r.origin || "Another program")} asks to run</div><h2>${esc(runName(r))}</h2>
        <p>Submitted ${whenText(r.started)} as run <code>${esc(r.id)}</code>. Nothing has touched the instruments.
        ${busy ? `Run ${esc(runName(busy))} is still going: approving now is refused until it ends.` : "Approving starts it now, within the station's limits."}</p></div>
      <div style="display:flex;gap:8px"><button class="btn" onclick="decide('${esc(r.id)}', false)">Reject<kbd>R</kbd></button><button class="btn primary" onclick="decide('${esc(r.id)}', true)">Approve and start<kbd>A</kbd></button></div>
    </div>
    <div class="two">
      <div class="box"><h2>${esc(r.entry ? `${r.entry}()` : "script")}<span class="r">${lines.length} lines · ${nw} that write to instruments are marked${copyButton(r.id)}</span></h2><pre class="src">${scriptHtml(r.script || "")}</pre></div>
      <div class="stack">
        <div class="box"><h2>Parameters</h2>${params.length ? `<table><tbody>${params.map(([k, v]) => `<tr><td><code>${esc(k)}</code></td><td class="num"><code>${esc(JSON.stringify(v))}</code></td></tr>`).join("")}</tbody></table>` : '<p class="empty">The script\'s defaults.</p>'}</div>
        <div class="box"><h2>What it will touch</h2><div class="placeholder"><b>Not worked out yet.</b> A later version reads the script for you: which parameters it sets, the range it asks for against the station's limits, and checks such as file or network access. Until then, the marked lines are the ones that look like writes, found by a simple pattern; read the script.</div></div>
      </div>
    </div>`;
  ST.hooks.key = (e) => {
    if (e.key === "a" || e.key === "A") decide(r.id, true);
    else if (e.key === "r" || e.key === "R") decide(r.id, false);
  };
  ST.hooks.runs = () => { const now = ST.runs?.find(x => x.id === id); if (now && now.status !== "pending") go("live", id); };
};

// -- the live view ---------------------------------------------------------------------------

const live = { id: "", log: [], rec: null };

// one lane per thing the run wrote, against time since it started: the station timeline
function drawTimeline(c, run) {
  const t0 = run.started, t1 = run.finished || Date.now() / 1000;
  const sets = ST.sets.filter(s => s.ts >= t0 - 0.5 && s.ts <= t1 + 0.5);
  const lanes = [...new Set(sets.map(s => s.key))];
  const laneH = 34, P = { l: 150, r: 18, t: 8, b: 34 };
  c.style.height = (P.t + P.b + Math.max(1, lanes.length) * laneH) + "px";
  const g = surface(c);
  if (!g) return;
  const tmax = Math.max(5, (t1 - t0) * (run.finished ? 1 : 1.04));
  const W = g.w - P.l - P.r, X = (t) => P.l + (t - t0) / tmax * W;
  frame(g, P, [0, tmax], [0, 1], "time since the run started (s)", "", { yTicks: false });
  const x = g.x;
  x.font = `12px ${cssVar("--code")}`;
  lanes.forEach((key, k) => {
    const top = P.t + k * laneH, mid = top + laneH / 2, col = TAB10[k % 10], pts = sets.filter(s => s.key === key);
    x.fillStyle = cssVar("--axis");
    const name = key.length > 20 ? "…" + key.slice(-19) : key;
    x.fillText(name, 8, mid + 4);
    if (k) { x.strokeStyle = cssVar("--line2"); x.beginPath(); x.moveTo(P.l + 1, top + .5); x.lineTo(P.l + W - 1, top + .5); x.stroke(); }
    const nums = pts.map(s => s.value).filter(isNum);
    x.strokeStyle = x.fillStyle = col;
    if (nums.length === pts.length && nums.length) {  // a numeric step line, scaled to its own range
      let lo = Math.min(...nums), hi = Math.max(...nums);
      if (hi === lo) { lo -= 1; hi += 1; }
      const Y = (v) => top + laneH - 5 - (v - lo) / (hi - lo) * (laneH - 10);
      x.lineWidth = 1.4; x.beginPath();
      pts.forEach((s, i) => { const px = X(s.ts), py = Y(s.value); if (i) { x.lineTo(px, Y(pts[i - 1].value)); x.lineTo(px, py); } else x.moveTo(px, py); });
      x.lineTo(X(Math.min(t1, t0 + tmax)), Y(pts.at(-1).value)); x.stroke();
      x.font = `11px ${cssVar("--ui")}`; x.fillStyle = cssVar("--faint");
      const u = pts[0].unit;
      x.fillText(`${fmtText(Math.min(...nums), u)} to ${fmtText(Math.max(...nums), u)}`, 8, mid + 16);
      x.font = `12px ${cssVar("--code")}`;
    } else {  // words (on, off) or operation calls: a tick and its value
      pts.forEach((s, i) => {
        const px = X(s.ts);
        x.fillRect(px - .5, top + 6, 1.5, laneH - 12);
        const text = String(s.call ? `(${s.value})` : fmtText(s.value, s.unit));
        const room = (i + 1 < pts.length ? X(pts[i + 1].ts) : P.l + W) - px - 6;
        if (room > 24) { x.font = `11.5px ${cssVar("--ui")}`; x.fillText(text.length * 6.5 > room ? text.slice(0, Math.max(1, room / 6.5 - 1)) + "…" : text, px + 4, mid + 4); x.font = `12px ${cssVar("--code")}`; }
      });
    }
  });
  if (!lanes.length) { x.fillStyle = cssVar("--faint"); x.font = `12px ${cssVar("--ui")}`; x.fillText(run.finished ? "No writes seen." : "No writes seen yet.", P.l + 10, P.t + 21); }
}

function holdToAbort(btn) {
  const bar = btn.querySelector("i");
  let t0 = 0, raf = 0, done = false;
  const stop = () => { cancelAnimationFrame(raf); t0 = 0; if (!done) bar.style.width = 0; };
  const tick = async () => {
    const p = Math.min(1, (performance.now() - t0) / 1000);
    bar.style.width = p * 100 + "%";
    if (p < 1) { raf = requestAnimationFrame(tick); return; }
    done = true;
    btn.querySelector("span").textContent = "Aborting…";
    try { await post("/api/runs/abort"); toast("Abort sent", "The script's cleanup runs, then the station puts every instrument in its safe state.", true); }
    catch (e) { done = false; bar.style.width = 0; btn.querySelector("span").textContent = "Hold to abort"; toast("Could not abort", esc(e.message), true, 9000); }
  };
  const begin = (e) => { if (t0 || done) return; e.preventDefault(); t0 = performance.now(); raf = requestAnimationFrame(tick); };
  btn.addEventListener("pointerdown", begin);
  ["pointerup", "pointerleave", "pointercancel"].forEach(ev => btn.addEventListener(ev, stop));
  btn.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && !e.repeat) begin(e); });
  btn.addEventListener("keyup", (e) => { if (e.key === " " || e.key === "Enter") stop(); });
}

function pickRun(id) {
  if (id) return id;
  const a = activeRun();
  if (a) return a.id;
  return (ST.runs || []).find(r => r.status !== "pending")?.id || "";
}

VIEWS.live = async (main, arg) => {
  if (!ST.runs) await loadRuns();
  const id = pickRun(arg);
  if (!id) {
    main.innerHTML = `<div class="head"><h1>Live</h1><span class="dim">The run in progress: its writes to the station, its log and its data.</span></div>
      <div class="box"><p class="empty">${ST.runsError ? esc(ST.runsError) : "Nothing has run on this PC yet. Submit a script with <code>flex run script.py</code>; it shows here while it runs."}</p></div>`;
    ST.hooks.runs = () => { if (pickRun("")) route(); };
    return;
  }
  if (live.id !== id) { live.id = id; live.log = []; live.rec = null; }
  const followActive = !arg;  // #live follows whatever runs next; #live/<id> stays on that run
  let shown = "";
  const refresh = async () => {
    const r = await api(`/api/runs/${encodeURIComponent(id)}?since=${live.log.length}`);
    if (ST.view !== "live" || live.id !== id) return;
    live.log.push(...r.log);
    live.rec = r;
    const fresh = r.status !== shown;
    if (fresh) { shown = r.status; renderLive(main, r); } else renderTick(r, r.log.length > 0);
    // rows while it runs; once it ended, one last read is enough
    if (fresh || r.status === "running" || !measCurrent()?.ended) {
      const changed = await measPoll(id).catch(() => false);
      if (ST.view === "live" && live.id === id && (changed || fresh)) measDraw();
    }
  };
  await refresh();
  const timer = setInterval(() => refresh().catch(() => {}), 1000);
  ST.cleanup.push(() => clearInterval(timer));
  const hooks = ST.hooks;
  hooks.event = () => { if (live.rec) { const c = $("#timeline"); if (c) drawTimeline(c, live.rec); } };
  hooks.resize = () => {
    if (!live.rec) return;
    const c = $("#timeline");
    if (c) drawTimeline(c, live.rec);
    drawResults(resultSeries(live.rec.result));
    measDraw();
  };
  hooks.runs = () => {
    if (followActive) { const a = activeRun(); if (a && a.id !== id) route(); }
  };
};

// a running run changes in place: a full redraw would drop a hold on the abort button
function renderTick(r, newLines) {
  if (newLines) {
    const log = $("#run-log"), atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    log.textContent = live.log.join("\n");
    if (atBottom) log.scrollTop = log.scrollHeight;
    $("#log-n").textContent = `${live.log.length} lines`;
  }
  const el = $("#live-time");
  if (el && r.status === "running") el.textContent = `running for ${span(Date.now() / 1000 - r.started)}`;
  const c = $("#timeline");
  if (c && r.status === "running") drawTimeline(c, r);
}

function renderLive(main, r) {
  const running = r.status === "running", series = resultSeries(r.result);
  const params = Object.entries(r.params || {}).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join("  ");
  const opened = performance.timeOrigin / 1000;
  const missed = opened > (r.finished || Infinity) ? ` This page opened after the run ended, so its writes were not seen: the station does not keep them.`
    : opened > r.started ? ` Writes made before this page opened, at ${hhmmss(opened)}, are not shown.` : "";
  const scroll = $("#run-log");
  const atBottom = !scroll || scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 4;
  main.innerHTML = `<div class="lhead">
      <div><div class="sub">Run <code>${esc(r.id)}</code> · ${esc(ORIGIN[r.origin || ""] ?? r.origin)}${r.entry ? ` · <code>${esc(r.entry)}()</code>` : ""} · started ${whenText(r.started)}</div>
        <h1>${esc(runName(r))}</h1>
        <div class="st"><span class="dot ${RUN_DOT[r.status] || ""}"></span> <span id="live-time">${running ? `running for ${span(Date.now() / 1000 - r.started)}` : `${RUN_WORD[r.status] || esc(r.status)}${r.finished ? ` at ${hhmmss(r.finished)}, after ${span(r.finished - r.started)}` : ""}`}</span>
          ${params ? ` · <code>${esc(params)}</code>` : ""}</div><div id="m-prog"></div></div>
      <div style="display:flex;flex-direction:column;gap:6px">${running
        ? '<button class="btn hold" id="abort"><i></i><span>Hold to abort</span></button><span class="faint" style="font-size:12px;text-align:center">hold 1 s · cleanup runs, then the bench goes safe</span>'
        : r.status === "pending" ? `<button class="btn primary" onclick="go('approve','${esc(r.id)}')">Review for approval</button>` : ""}</div>
    </div>
    ${r.error ? `<div class="box" style="border-color:var(--fault);margin-bottom:12px"><h2 class="bad-t">The run ${esc(RUN_WORD[r.status] || r.status)}</h2>${String(r.error).trim() !== r.status ? `<pre class="log" style="color:var(--fault)">${esc(r.error)}</pre>` : ""}</div>` : ""}
    <div class="side">
      <div class="stack">
        ${measBox()}
        <div class="box"><h2>Station timeline<span class="r">every write while it ran, from the station's own events</span></h2>
          <canvas class="timeline" id="timeline"></canvas>
          <div class="why">Needs nothing from the script: a run that records no measurement still shows what it did to the station.
${missed}</div></div>
        ${series.length ? resultPlots(series) : !running && r.status === "done" ? '<div class="box"><h2>Result</h2><p class="empty">The script returned no numeric arrays to plot.</p></div>' : ""}
      </div>
      <div class="stack">
        <div class="box"><h2>Log<span class="r" id="log-n">${live.log.length} lines</span></h2><pre class="log" id="run-log">${esc(live.log.join("\n")) || "No output yet."}</pre></div>
        ${(r.experiments || []).length ? `<div class="box"><h2>Experiments</h2><div class="kv">${r.experiments.map(e => `<dt>id</dt><dd><a href="#log/${esc(e)}"><code>${esc(e)}</code></a></dd>`).join("")}</div></div>` : ""}
        ${r.script ? `<div class="box"><h2>Script<span class="r">${r.script.split("\n").length} lines${copyButton(r.id)}</span></h2><pre class="src" style="max-height:320px">${scriptHtml(r.script)}</pre></div>` : ""}
      </div>
    </div>`;
  drawTimeline($("#timeline"), r);
  const btn = $("#abort");
  if (btn) holdToAbort(btn);
  const log = $("#run-log");
  if (atBottom) log.scrollTop = log.scrollHeight;
  if (series.length) drawResults(series);
  measBind();
  measDraw();
}

// x = the first array, y = the others of the same length; otherwise each against its index
function resultPlan(series) {
  const [xName, xs] = series[0];
  const same = series.slice(1).filter(([, v]) => v.length === xs.length);
  if (same.length) return same.map(([n, v]) => ({ xname: xName, x: xs, yname: n, y: v }));
  return series.map(([n, v]) => ({ xname: "index", x: v.map((_, i) => i), yname: n, y: v }));
}
function resultPlots(series) {
  return resultPlan(series).map((p, i) => `<div class="box"><h2>${esc(p.yname)} against ${esc(p.xname)}<span class="r">${p.y.length} points, from the run's result</span></h2><canvas class="plot" id="res-${i}"></canvas></div>`).join("");
}
function drawResults(series) {
  resultPlan(series).forEach((p, i) => { const c = $(`#res-${i}`); if (c) linePlot(c, [{ x: p.x, y: p.y, name: p.yname }], { xname: p.xname, yname: p.yname }); });
}
