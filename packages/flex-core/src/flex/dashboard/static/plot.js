// Plots that look like figures: white ground, a black frame with inward ticks on all four
// sides, axis labels as "name (unit)", matplotlib's tab10 for lines and viridis for order.
"use strict";

const TAB10 = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf"];
const VIRIDIS = [[68, 1, 84], [72, 40, 120], [62, 74, 137], [49, 104, 142], [38, 130, 142], [31, 158, 137], [53, 183, 121], [109, 205, 89], [180, 222, 44], [253, 231, 37]];
const RDBU = [[5, 48, 97], [33, 102, 172], [67, 147, 195], [146, 197, 222], [209, 229, 240], [247, 247, 247], [253, 219, 199], [244, 165, 130], [214, 96, 77], [178, 24, 43], [103, 0, 31]];
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

function cmap(map, t) {
  t = Math.max(0, Math.min(1, t));
  const s = t * (map.length - 1), i = Math.min(map.length - 2, Math.floor(s)), u = s - i;
  return `rgb(${map[i].map((c, k) => Math.round(c + (map[i + 1][k] - c) * u))})`;
}

// SI prefixes, for values and for axis units
const PREFIX = [[1e9, "G"], [1e6, "M"], [1e3, "k"], [1, ""], [1e-3, "m"], [1e-6, "µ"], [1e-9, "n"], [1e-12, "p"], [1e-15, "f"]];
const SI_UNITS = new Set(["V", "A", "Hz", "s", "W", "T", "Ω", "Ohm", "ohm", "F", "H", "S", "m", "g", "Pa", "J", "C", "K", "rad"]);
function siScale(maxAbs, unit) {
  if (!SI_UNITS.has(unit) || !isFinite(maxAbs) || maxAbs === 0) return { k: 1, unit };
  for (const [k, p] of PREFIX) if (maxAbs >= k * 0.9995) return { k, unit: p + unit };
  return { k: 1e-15, unit: "f" + unit };
}

function surface(c, clear = false) {
  const r = devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight;
  if (!w || !h) return null;
  if (c.width !== Math.round(w * r) || c.height !== Math.round(h * r)) { c.width = Math.round(w * r); c.height = Math.round(h * r); }
  const x = c.getContext("2d");
  x.setTransform(r, 0, 0, r, 0, 0);
  x.clearRect(0, 0, w, h);
  if (!clear) { x.fillStyle = cssVar("--plot-bg"); x.fillRect(0, 0, w, h); }
  return { x, w, h };
}

function niceTicks(lo, hi, n = 5) {
  const span = hi - lo;
  if (!(span > 0) || !isFinite(span)) return [lo];
  const step0 = span / n, mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map(s => s * mag).find(s => s >= step0 * 0.999);
  const out = [];
  for (let t = Math.ceil(lo / step - 1e-9) * step; t <= hi + step * 1e-6; t += step) out.push(+t.toPrecision(12));
  return out;
}
const tickText = (t) => {
  const a = Math.abs(t);
  const s = a !== 0 && (a >= 1e5 || a < 1e-3) ? t.toExponential(1) : String(+t.toPrecision(6));
  return s.replace("-", "−");
};

// a range with the user's limits put in: lim is [lo, hi] in the data's own units, either one null for auto
function withLim(r, lim, k) {
  if (!lim) return r;
  const lo = Number.isFinite(lim[0]) ? lim[0] / k : r[0], hi = Number.isFinite(lim[1]) ? lim[1] / k : r[1];
  return lo < hi ? [lo, hi] : r;
}

// draw inside the frame only, so set limits cut the data at the axes
function clipTo(x, f, draw) {
  const r = new Path2D();  // its own path: the one being drawn stays as it is
  r.rect(f.P.l, f.P.t, f.W, f.Hh);
  x.save(); x.clip(r);
  draw();
  x.restore();
}

function padRange(lo, hi, frac = 0.06) {
  if (!isFinite(lo) || !isFinite(hi)) return [-1, 1];
  if (hi - lo <= Math.abs(hi) * 1e-12) { const d = Math.abs(hi) * 0.05 || 1; return [lo - d, hi + d]; }
  const p = (hi - lo) * frac;
  return [lo - p, hi + p];
}

// the frame of a figure; returns data -> pixel maps
function frame(g, P, xr, yr, xl, yl, opt = {}) {
  const { x, w, h } = g, ax = cssVar("--axis"), W = w - P.l - P.r, Hh = h - P.t - P.b;
  const X = (v) => P.l + (v - xr[0]) / (xr[1] - xr[0]) * W, Y = (v) => P.t + Hh - (v - yr[0]) / (yr[1] - yr[0]) * Hh;
  x.font = `12px ${cssVar("--ui")}`; x.fillStyle = ax; x.strokeStyle = ax; x.lineWidth = 1;
  for (const t of niceTicks(...xr)) {
    const px = Math.round(X(t)) + .5;
    if (px < P.l - 1 || px > P.l + W + 1) continue;
    x.beginPath(); x.moveTo(px, P.t + Hh); x.lineTo(px, P.t + Hh - 5); x.moveTo(px, P.t); x.lineTo(px, P.t + 5); x.stroke();
    const s = tickText(t); x.fillText(s, px - x.measureText(s).width / 2, P.t + Hh + 15);
  }
  for (const t of opt.yTicks === false ? [] : niceTicks(...yr, Hh < 120 ? 3 : 5)) {
    const py = Math.round(Y(t)) + .5;
    if (py < P.t - 1 || py > P.t + Hh + 1) continue;
    x.beginPath(); x.moveTo(P.l, py); x.lineTo(P.l + 5, py); x.moveTo(P.l + W, py); x.lineTo(P.l + W - 5, py); x.stroke();
    const s = tickText(t); x.fillText(s, P.l - 7 - x.measureText(s).width, py + 4);
  }
  x.strokeRect(P.l + .5, P.t + .5, W, Hh);
  if (xl) x.fillText(xl, P.l + W / 2 - x.measureText(xl).width / 2, h - 6);
  if (yl) { x.save(); x.translate(14, P.t + Hh / 2); x.rotate(-Math.PI / 2); x.fillText(yl, -x.measureText(yl).width / 2, 0); x.restore(); }
  const ix = (px) => xr[0] + (px - P.l) / W * (xr[1] - xr[0]), iy = (py) => yr[0] + (P.t + Hh - py) / Hh * (yr[1] - yr[0]);
  return { X, Y, W, Hh, ix, iy, P, inside: (px, py) => px >= P.l && px <= P.l + W && py >= P.t && py <= P.t + Hh };
}

const label = (name, unit) => unit ? `${name} (${unit})` : name;

// series: [{x: [...], y: [...], name}], one x unit and one y unit
function linePlot(c, series, opt = {}) {
  const g = surface(c);
  if (!g) return;
  series = series.filter(s => s.y.length);
  if (!series.length) return null;
  const all = (k) => series.flatMap(s => s[k]).filter(Number.isFinite);
  const xs = all("x"), ys = all("y");
  const sx = siScale(Math.max(...xs.map(Math.abs)), opt.xunit || ""), sy = siScale(Math.max(...ys.map(Math.abs)), opt.yunit || "");
  const xr = withLim(padRange(Math.min(...xs) / sx.k, Math.max(...xs) / sx.k, 0.02), opt.xlim, sx.k), yr = withLim(padRange(Math.min(...ys) / sy.k, Math.max(...ys) / sy.k), opt.ylim, sy.k);
  const P = { l: 62, r: series.length > 1 ? 120 : 18, t: 12, b: 40 };
  const f = frame(g, P, xr, yr, label(opt.xname || "x", sx.unit), label(opt.yname || (series.length === 1 ? series[0].name : "y"), sy.unit));
  const x = g.x;
  const out = { f, sx, sy };
  series.forEach((s, k) => {
    x.strokeStyle = x.fillStyle = TAB10[k % 10]; x.lineWidth = 1.5;
    x.beginPath();
    let started = false;
    s.y.forEach((v, i) => {
      const a = s.x[i];
      if (!Number.isFinite(v) || !Number.isFinite(a)) { started = false; return; }
      started ? x.lineTo(f.X(a / sx.k), f.Y(v / sy.k)) : x.moveTo(f.X(a / sx.k), f.Y(v / sy.k));
      started = true;
    });
    clipTo(x, f, () => {
      x.stroke();
      if (s.y.length <= 60) s.y.forEach((v, i) => { if (Number.isFinite(v)) { x.beginPath(); x.arc(f.X(s.x[i] / sx.k), f.Y(v / sy.k), 2.4, 0, 7); x.fill(); } });
    });
    if (series.length > 1) { x.font = `12px ${cssVar("--ui")}`; x.fillRect(g.w - P.r + 10, P.t + 6 + k * 16, 14, 2); x.fillText(s.name, g.w - P.r + 30, P.t + 11 + k * 16); }
  });
  return out;
}

// a sparkline: the values only, no frame
function spark(c, data, color) {
  const g = surface(c, true);
  if (!g || !data || data.length < 2) return;
  let lo = Infinity, hi = -Infinity;
  for (const v of data) { if (v < lo) lo = v; if (v > hi) hi = v; }
  if (hi - lo <= Math.abs(hi) * 1e-12) { lo -= Math.abs(lo) * 0.01 || 1; hi += Math.abs(hi) * 0.01 || 1; }
  const x = g.x;
  x.beginPath();
  data.forEach((v, i) => { const px = i / (data.length - 1) * (g.w - 1), py = g.h - 2 - (v - lo) / (hi - lo) * (g.h - 4); i ? x.lineTo(px, py) : x.moveTo(px, py); });
  x.strokeStyle = color || cssVar("--brand"); x.lineWidth = 1; x.stroke();
}

// a colour bar on the right of a figure
function colorbar(g, P, lo, hi, map, text) {
  const { x, w, h } = g, bx = w - P.r + 16, top = P.t, bh = h - P.t - P.b;
  for (let k = 0; k < bh; k++) { x.fillStyle = cmap(map, 1 - k / bh); x.fillRect(bx, top + k, 12, 1); }
  x.strokeStyle = cssVar("--axis"); x.strokeRect(bx + .5, top + .5, 12, bh);
  x.fillStyle = cssVar("--axis"); x.font = `11.5px ${cssVar("--ui")}`;
  if (hi > lo) for (const t of niceTicks(lo, hi, 4)) { const py = top + bh - (t - lo) / (hi - lo) * bh; x.fillText(tickText(t), bx + 16, py + 4); }
  x.save(); x.translate(w - 6, top + bh / 2); x.rotate(-Math.PI / 2); x.fillText(text, -x.measureText(text).width / 2, 0); x.restore();
}

const extent = (vals) => {
  let lo = Infinity, hi = -Infinity;
  for (const v of vals) if (Number.isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; }
  return [lo, hi];
};

// One line per value of the outer axis, coloured by it (viridis).
// o: {groups: [{c, x: [], y: []}], crange, xname, xunit, yname, yunit, cname, cunit}
function tracesPlot(c, o) {
  const g = surface(c);
  if (!g) return null;
  const xs = o.groups.flatMap(s => s.x), ys = o.groups.flatMap(s => s.y);
  const [x0, x1] = extent(xs), [y0, y1] = extent(ys);
  const sx = siScale(Math.max(Math.abs(x0), Math.abs(x1)), o.xunit || ""), sy = siScale(Math.max(Math.abs(y0), Math.abs(y1)), o.yunit || "");
  const sc = siScale(Math.max(Math.abs(o.crange[0]), Math.abs(o.crange[1])), o.cunit || "");
  const P = { l: 66, r: 92, t: 12, b: 40 };
  const f = frame(g, P, withLim(padRange(x0 / sx.k, x1 / sx.k, 0.02), o.xlim, sx.k), withLim(padRange(y0 / sy.k, y1 / sy.k), o.ylim, sy.k), label(o.xname, sx.unit), label(o.yname, sy.unit));
  const x = g.x, [c0, c1] = o.crange;
  o.groups.forEach((s, k) => {
    x.beginPath();
    let on = false;
    s.y.forEach((v, i) => {
      if (!Number.isFinite(v) || !Number.isFinite(s.x[i])) { on = false; return; }
      const px = f.X(s.x[i] / sx.k), py = f.Y(v / sy.k);
      on ? x.lineTo(px, py) : x.moveTo(px, py);
      on = true;
    });
    x.strokeStyle = cmap(VIRIDIS, c1 > c0 ? (s.c - c0) / (c1 - c0) : 0.5);
    x.lineWidth = k === o.groups.length - 1 && o.live ? 2 : 1;
    clipTo(x, f, () => x.stroke());
  });
  colorbar(g, P, c0 / sc.k, c1 / sc.k, VIRIDIS, label(o.cname, sc.unit));
  return { f, sx, sy };
}

// The same rows as a map: inner axis across, outer up, y as colour. Diverging when y changes sign.
// o: {pts: [[xi, yo, v]], xrange, yrange, nx, ny, xname, xunit, yname, yunit, vname, vunit}
function mapPlot(c, o) {
  const g = surface(c);
  if (!g) return null;
  const sx = siScale(Math.max(...o.xrange.map(Math.abs)), o.xunit || ""), sy = siScale(Math.max(...o.yrange.map(Math.abs)), o.yunit || "");
  const [v0, v1] = extent(o.pts.map(p => p[2]));
  const sv = siScale(Math.max(Math.abs(v0), Math.abs(v1)), o.vunit || "");
  const div = v0 < 0 && v1 > 0, m = Math.max(Math.abs(v0), Math.abs(v1));
  const lo = div ? -m : v0, hi = div ? m : v1, map = div ? RDBU : VIRIDIS;
  const P = { l: 66, r: 92, t: 12, b: 40 };
  const half = (r, n) => n > 1 ? (r[1] - r[0]) / (n - 1) / 2 : Math.abs(r[0]) * 0.05 || 0.5;
  const hx = half(o.xrange, o.nx), hy = half(o.yrange, o.ny);
  const xr = withLim([(o.xrange[0] - hx) / sx.k, (o.xrange[1] + hx) / sx.k], o.xlim, sx.k), yr = withLim([(o.yrange[0] - hy) / sy.k, (o.yrange[1] + hy) / sy.k], o.ylim, sy.k);
  let f = frame(g, P, xr, yr, "", "");
  clipTo(g.x, f, () => {
    for (const [a, b, v] of o.pts) {
      if (!Number.isFinite(v)) continue;
      g.x.fillStyle = cmap(map, hi > lo ? (v - lo) / (hi - lo) : 0.5);
      const xa = f.X((a - hx) / sx.k), xb = f.X((a + hx) / sx.k), ya = f.Y((b + hy) / sy.k), yb = f.Y((b - hy) / sy.k);
      g.x.fillRect(xa, ya, xb - xa + .6, yb - ya + .6);
    }
  });
  f = frame(g, P, xr, yr, label(o.xname, sx.unit), label(o.yname, sy.unit));  // ticks over the cells
  colorbar(g, P, lo / sv.k, hi / sv.k, map, label(o.vname, sv.unit));
  return { f, sx, sy };
}
