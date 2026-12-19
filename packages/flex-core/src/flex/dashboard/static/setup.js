// Logbook (experiments by day) and Setup (this PC's station, another station, apps, flex.toml, drivers).
"use strict";

const isoSec = (iso) => iso ? Date.parse(String(iso).replace(" ", "T")) / 1000 : NaN;
const dayName = (sec) => {
  const d = new Date(sec * 1000), today = new Date(), y = new Date(Date.now() - 864e5);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
};
const timeOf = (iso) => { const s = isoSec(iso); return Number.isFinite(s) ? hhmm(s) : "–"; };

function simpleTable(headers, rows, empty) {
  if (!rows.length) return `<p class="empty">${empty}</p>`;
  return `<table><thead><tr>${headers.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`;
}

// -- Logbook ---------------------------------------------------------------------------------

VIEWS.log = async (main, id) => {
  const list = await api("/api/experiments?limit=200");
  if (ST.view !== "log") return;
  let lastDay = "";
  const rows = list.map(e => {
    const t = isoSec(e.start_time), day = Number.isFinite(t) ? dayName(t) : "Undated";
    const group = day !== lastDay ? `<tr class="group"><td colspan="5">${esc(day)}</td></tr>` : "";
    lastDay = day;
    return group + `<tr class="click${e.id === id ? " sel" : ""}" onclick="go('log','${esc(e.id)}')"><td class="num" style="width:60px">${timeOf(e.start_time)}</td>
      <td><b>${esc(e.name || "unnamed")}</b><div class="faint" style="font-size:12px"><code>${esc(e.id)}</code></div></td><td>${esc(e.user)}</td><td>${esc(e.host || "–")}</td>
      <td>${e.end_time ? `<span class="dim">ended ${timeOf(e.end_time)}</span>` : '<span class="dot run"></span> <span style="color:var(--brand)">open</span>'}</td></tr>`;
  });
  main.innerHTML = `<div class="head"><h1>Logbook</h1><span class="dim">What was measured on this PC, by whom, and where the data is, newest first.</span></div>
    <div class="side" style="grid-template-columns:minmax(0,1fr) minmax(0,1.2fr)">
      <div class="box">${simpleTable(["", "experiment", "user", "host", ""], rows, "No experiments recorded yet. Scripts that use <code>flex_exp.Experiment</code> appear here.")}</div>
      <div class="stack" id="exp-detail">${id ? '<div class="box"><p class="empty">Loading…</p></div>' : '<div class="box"><p class="empty">Choose an experiment to see its measurements, notes and data files.</p></div>'}</div>
    </div>`;
  if (id) experimentDetail(id).catch(e => { $("#exp-detail").innerHTML = `<div class="box"><p class="empty">${esc(e.message)}</p></div>`; });
};

async function experimentDetail(id) {
  const d = await api(`/api/experiments/${encodeURIComponent(id)}`);
  const box = $("#exp-detail");
  if (!box) return;
  const e = d.experiment;
  const block = (title, headers, rows) => rows.length ? `<div class="box"><h2>${title}<span class="r">${rows.length}</span></h2>${simpleTable(headers, rows, "")}</div>` : "";
  box.innerHTML = `<div class="box"><h2>${esc(e.name || "unnamed")}<span class="r"><code>${esc(e.id)}</code></span></h2>
      <dl class="kv"><dt>user</dt><dd>${esc(e.user)}</dd><dt>host</dt><dd>${esc(e.host || "–")}</dd>
        <dt>started</dt><dd>${esc(String(e.start_time || "").replace("T", " ").slice(0, 19))}</dd><dt>ended</dt><dd>${e.end_time ? esc(String(e.end_time).replace("T", " ").slice(0, 19)) : "still open"}</dd></dl></div>`
    + block("Measurements", ["", "name", "result", "file"], d.measurements.map(m => `<tr><td class="num">${timeOf(m.start_time)}</td><td>${esc(m.name || "–")}<div class="faint" style="font-size:12px"><code>${esc(m.id)}</code></div></td>
        <td>${m.aborted ? '<span class="bad-t">aborted</span>' : '<span class="ok-t">complete</span>'}</td><td><code style="overflow-wrap:anywhere">${esc(m.file ? m.file.uri : "–")}</code></td></tr>`))
    + block("Notes", ["", "note"], d.notes.map(n => `<tr><td class="num">${timeOf(n.time)}</td><td>${esc(n.text)}</td></tr>`))
    + block("Instruments", ["name", "driver", "address"], d.instruments.map(i => `<tr><td>${esc(i.name)}</td><td><code>${esc(i.driver)}</code></td><td><code>${esc(i.address || "–")}</code></td></tr>`))
    + block("Cells", ["", "#", "", "source"], d.cells.map(c => `<tr><td class="num">${timeOf(c.time)}</td><td class="num">${c.execution_count ?? "–"}</td>
        <td>${c.success ? '<span class="ok-t">ok</span>' : '<span class="bad-t">error</span>'}</td><td><code>${esc(c.source)}</code></td></tr>`))
    + block("Log", ["", "level", "message"], d.logs.map(l => `<tr><td class="num">${timeOf(l.time)}</td><td>${esc(l.level)}</td><td>${esc(l.message)}</td></tr>`));
}

// -- Setup --------------------------------------------------------------------------------------

async function appAction(action) {
  const run = activeRun();
  if (action !== "start" && !await ask(`${action === "stop" ? "Stop" : "Restart"} the station?`,
    run ? `Run ${runName(run)} is aborted first, with its cleanup.` : "Nothing is running.", action === "stop" ? "Stop station" : "Restart station", !!run || action === "stop")) return;
  try { await post(`/api/app/${action}`); toast(action === "start" ? "Station started" : action === "stop" ? "Station stopped" : "Station restarted"); }
  catch (e) { toast(`Could not ${action} the station`, esc(e.message), true, 9000); }
  await Promise.all([loadApp(), loadStation()]);
  route();
}

function useStation(host, port) {
  ST.target = host ? { host, port } : null;
  if (ST.target) sessionStorage.setItem("flex-target", JSON.stringify(ST.target)); else sessionStorage.removeItem("flex-target");
  ST.station = null;
  loadStation().then(() => go("bench"));
}
const useLocal = () => useStation(null);
function connectStation() {
  const host = $("#st-host").value.trim(), port = Number($("#st-port").value);
  if (!host || !port) return toast("Enter a host and a port", "", true);
  useStation(host, port);
}

const SETUP_TABS = [["station", "Station"], ["apps", "Apps"], ["config", "flex.toml"], ["drivers", "Drivers"]];

VIEWS.setup = async (main, tab) => {
  tab = SETUP_TABS.some(([t]) => t === tab) ? tab : "station";
  main.innerHTML = `<div class="head"><h1>Setup</h1><span class="dim">Set once, rarely changed.</span>
      <div class="tools"><div class="tabs">${SETUP_TABS.map(([t, n]) => `<button class="${t === tab ? "on" : ""}" onclick="go('setup','${t}')">${n}</button>`).join("")}</div></div></div><div id="setup-body"></div>`;
  await ({ station: setupStation, apps: setupApps, config: setupConfig, drivers: setupDrivers })[tab]($("#setup-body"));
};

function setupStation(box) {
  const render = () => {
    const a = ST.app, s = ST.station;
    const failed = Object.keys(a?.failed || {});
    const state = !a ? "FLEX is not answering" : a.station ? "running" : a.error ? "not started" : "stopped";
    const clients = s?.ok ? s.clients || [] : [];
    box.innerHTML = `<div class="two">
      <div class="stack">
        <div class="box"><h2><span class="dot ${a?.station ? (failed.length ? "warn" : "ok") : a?.error ? "bad" : ""}"></span>This PC's station<span class="r">${esc(state)}</span></h2>
          <dl class="kv"><dt>station</dt><dd>${a?.station ? "running" : "stopped"}${a?.instruments?.length ? `: ${esc(a.instruments.join(", "))}` : ""}</dd>
            ${failed.length ? `<dt>not connected</dt><dd class="bad-t">${esc(failed.join(", "))}</dd>` : ""}
            ${Object.keys(s?.released || {}).length ? `<dt>released</dt><dd><a href="#setup/apps">${esc(Object.keys(s.released).join(", "))}</a></dd>` : ""}
            <dt>runner</dt><dd>${!a?.runner_enabled ? "disabled in flex.toml" : a?.runner ? (a.run ? `running ${esc(runName(a.run))}` : "idle") : "stopped"}</dd>
            ${a?.pending ? `<dt>waiting</dt><dd><a href="#runs">${a.pending} run${a.pending > 1 ? "s" : ""} for approval</a></dd>` : ""}
            ${a?.error ? `<dt>error</dt><dd class="bad-t">${esc(a.error)}</dd>` : ""}</dl>
          <div class="row-tools">${a?.station
            ? '<button class="btn" onclick="appAction(\'restart\')">Restart</button><button class="btn danger" onclick="appAction(\'stop\')">Stop</button><span class="faint">Restarting connects every instrument again and reads flex.toml.</span>'
            : '<button class="btn primary" onclick="appAction(\'start\')">Start station</button>'}</div></div>
        <div class="box"><h2>Show another station<span class="r">any PC running FLEX</span></h2>
          <div class="row-tools"><input class="field" id="st-host" style="width:180px" placeholder="host" value="${esc(ST.target?.host || "")}" onkeydown="if(event.key==='Enter')connectStation()">
            <input class="field" id="st-port" style="width:90px" type="number" placeholder="port" value="${esc(ST.target?.port || "")}" onkeydown="if(event.key==='Enter')connectStation()">
            <button class="btn" onclick="connectStation()">Connect</button>${ST.target ? '<button class="btn" onclick="useLocal()">Back to this PC</button>' : ""}</div>
          <div class="why">Showing <code>${esc(s?.address || "–")}</code>${s?.ok ? ` (${esc(s.station)})` : " (not reachable)"}. Bench, the command line and Make safe act on the station shown.
            Runs and the Logbook are always this PC's.</div></div>
      </div>
      <div class="box"><h2>Clients<span class="r">heard from in the last 10 min</span></h2>${simpleTable(["client", "from", "requests", "last"], clients.map(c => `<tr><td>${esc(c.client || "unnamed")}</td><td><code>${esc(c.address || "–")}</code></td>
        <td class="num">${c.requests}</td><td class="num">${ago(c.last)}</td></tr>`), "No clients yet.")}</div>
    </div>`;
  };
  render();
  ST.hooks.station = render;
  ST.hooks.reshape = render;
}

// -- Apps: installed apps, and whether FLEX holds their instrument or has released it to them --

// Where an app's instrument is on the station shown: held, released (with since when), absent.
function appInstrument(app, s) {
  if (!s?.ok) return { state: "off" };
  // an app that owns its hardware and serves it: flex.toml lists it as flex.remote at its port
  for (const name of app.entries || []) {
    if (s.instruments?.[name]) return { state: "served", name };
    if (s.failed?.[name]) return { state: "unreached", name, error: s.failed[name] };
  }
  if (app.instrument) {
    for (const [name, inst] of Object.entries(s.instruments || {}))
      if (inst.class === app.instrument) return { state: "held", name, partOf: inst.part_of };
    for (const [top, r] of Object.entries(s.released || {}))
      for (const [name, cls] of Object.entries(r.classes || {}))
        if (cls === app.instrument) return { state: "released", name, top, since: r.since };
  }
  return { state: app.port ? "unlisted" : app.instrument ? "absent" : "none" };
}

async function setupApps(box) {
  let apps = await api("/api/apps");
  const render = () => {
    const s = ST.station, local = !!s?.local, lease = s?.ok ? s.lease : null;
    const rows = apps.map(a => {
      const i = appInstrument(a, s);
      const running = a.port ? (a.running ? `<span class="dot ok"></span> running, serving on port ${a.port}`
        : `<span class="dot"></span> <span class="faint">not running (serves on port ${a.port})</span>`) : "";
      const status = {
        off: '<span class="faint">station not reachable</span>',
        none: '<span class="faint">no instrument declared</span>',
        absent: '<span class="faint">not in this station\'s flex.toml</span>',
        unlisted: `<span class="faint">not in this station's flex.toml: add</span> <code>[instruments.&lt;name&gt;] driver = "flex.remote", address = "tcp://localhost:${a.port}"</code>`,
        served: a.running ? `<span class="dot ok"></span> FLEX uses it as <code>${esc(i.name)}</code>`
          : `<span class="dot warn"></span> FLEX lists it as <code>${esc(i.name)}</code>; its requests fail until the app runs again`,
        unreached: `<span class="dot warn"></span> listed as <code>${esc(i.name)}</code>, not connected <span class="faint">${a.running ? "" : "(start the app)"}</span>`,
        held: `<span class="dot ok"></span> held by FLEX as <code>${esc(i.name)}</code>${i.partOf ? ` <span class="faint">(part of ${esc(i.partOf)})</span>` : ""}`,
        released: `<span class="dot warn"></span> released: <code>${esc(i.name)}</code> <span class="faint">${i.since ? ago(i.since) : ""}${i.top && i.top !== i.name ? `, with ${esc(i.top)}` : ""}</span>`,
      }[i.state];
      const who = i.top || i.name;
      let action = "";
      if (i.state === "unreached" && a.running)
        action = `<button class="btn small primary" title="${esc(i.error || "")}" onclick="handOver('acquire','${esc(who)}','${esc(a.title)}')">Connect</button>`;
      else if (i.state === "held" && !i.partOf)
        action = `<button class="btn small" ${lease ? `disabled title="${esc(lease)} holds the station"` : 'title="Close it in FLEX so the app can open the hardware itself"'} onclick="handOver('release','${esc(who)}','${esc(a.title)}')">Release</button>`;
      else if (i.state === "released")
        action = `<button class="btn small primary" ${lease ? `disabled title="${esc(lease)} holds the station"` : 'title="Connect it in FLEX again. Close the app first."'} onclick="handOver('acquire','${esc(who)}','${esc(a.title)}')">Acquire</button>`;
      const open = local && !a.running ? `<button class="btn small" title="Start the app on this PC" onclick="openApp('${esc(a.name)}','${esc(a.title)}')">Open</button>` : "";
      return `<tr><td><b>${esc(a.title)}</b><div class="faint" style="font-size:12px">${esc(a.description)}</div></td>
        <td>${running}</td><td>${status}</td><td class="num">${action} ${open}</td></tr>`;
    });
    box.innerHTML = `<div class="box"><h2>Apps<span class="r">${apps.length} installed beside this FLEX</span></h2>
      ${simpleTable(["app", "running", "its instrument on " + esc(s?.ok ? s.station : "the station"), ""], rows, "No apps installed. An app is a package in <code>apps/</code>, installed with <code>pip install -e</code>.")}
      <div class="why">Each app owns its hardware and serves it on its own port, like the LabVIEW apps serve the lock-in; FLEX lists it with
        <code>driver = "flex.remote"</code>. The app's window keeps working while FLEX uses it: while a run holds the station, the window shows what the run does
        and its controls wait. An app started after FLEX connects by itself; <b>Connect</b> retries. Quitting an app takes its instrument out of FLEX until it runs again.</div></div>`;
  };
  render();
  const refresh = async () => { try { apps = await api("/api/apps"); render(); } catch (e) { /* keep the last list */ } };
  ST.hooks.station = refresh;
  ST.hooks.reshape = refresh;
}

async function handOver(action, name, title) {
  const release = action === "release";
  if (release && !await ask(`Release ${name} from FLEX?`,
    `FLEX closes ${name} (and its parts) so ${title} can open the hardware. Runs, ELVIS and the Bench cannot use it until you acquire it again.`, "Release")) return;
  try {
    const r = await post(`/api/stations/${action}`, { address: address(), instrument: name });
    toast(release ? `${name} released` : `${name} connected`, esc(release ? `${title} can open it now.` : (r.names || []).join(", ")));
  } catch (e) { toast(`Could not ${action} ${name}`, esc(e.message), true, 9000); }
  await loadStation();
}

async function openApp(name, title) {
  try { await post(`/api/apps/${encodeURIComponent(name)}/open`); toast(`Starting ${title}`); }
  catch (e) { toast(`Could not start ${title}`, esc(e.message), true, 9000); }
}

async function setupConfig(box) {
  const raw = await api("/api/config/raw");
  box.innerHTML = `<div class="box"><h2>flex.toml<span class="r"><code>${esc(raw.path)}</code></span></h2>
      <textarea class="cfg" id="cfg" spellcheck="false">${esc(raw.text)}</textarea>
      <div class="row-tools"><button class="btn primary" onclick="saveConfig()">Save</button><span class="faint">One file describes this PC: its instruments, their limits and safe states, and the service settings.
        Saving checks it first. An idle station restarts with it; a station running a script is left alone until you restart it.</span></div></div>`;
  $("#cfg").addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); saveConfig(); } });
}

async function saveConfig() {
  try {
    const r = await api("/api/config/raw", { method: "PUT", body: JSON.stringify({ text: $("#cfg").value }) });
    toast("Saved", esc(r.restarted ? "The station restarted with it." : r.run ? `Restart the station after run ${r.run.name || r.run.id} to apply it.` : "Start the station to apply it."));
    await Promise.all([loadApp(), loadStation()]);
  } catch (e) { toast("Not saved", esc(e.message), true, 0); }
}

async function setupDrivers(box) {
  const list = await api("/api/drivers");
  box.innerHTML = `<div class="box"><h2>Drivers<span class="r">${list.length} in this environment</span></h2>
    <div class="row-tools"><input class="field" id="drv-q" style="width:280px" placeholder="Search drivers"></div><div id="drv-list"></div></div>`;
  const render = () => {
    const q = $("#drv-q").value.trim().toLowerCase();
    const hits = list.filter(d => !q || d.name.toLowerCase().includes(q) || d.ref.toLowerCase().includes(q));
    $("#drv-list").innerHTML = simpleTable(["name in flex.toml", "class", ""], hits.map(d => `<tr><td><code>${esc(d.name)}</code></td><td><code class="dim">${esc(d.ref)}</code></td>
      <td class="num"><span data-probe="${esc(d.name)}"></span> <button class="btn small" title="Connect with the driver's defaults and ask for its identity" onclick="probeDriver(this,'${esc(d.name)}')">Probe</button></td></tr>`), "No driver matches.");
  };
  $("#drv-q").addEventListener("input", render);
  render();
}

async function probeDriver(button, name) {
  button.disabled = true;
  const cell = $(`[data-probe="${CSS.escape(name)}"]`);
  cell.className = "faint"; cell.textContent = "connecting…";
  try {
    const r = await post(`/api/drivers/${encodeURIComponent(name)}/probe`);
    cell.className = r.ok ? "ok-t" : "bad-t";
    cell.textContent = r.ok ? (r.idn.model || "answered") : String(r.error).slice(0, 80);
    cell.title = r.ok ? JSON.stringify(r.idn) : r.error;
  } catch (e) { cell.className = "bad-t"; cell.textContent = e.message; }
  button.disabled = false;
}
