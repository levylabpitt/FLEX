// Plots that look like figures: white ground, a black frame with inward ticks on all four
// sides, axis labels as "name (unit)", matplotlib's tab10 for lines and viridis for order.
"use strict";

const TAB10 = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf"];
const VIRIDIS = [[68, 1, 84], [72, 40, 120], [62, 74, 137], [49, 104, 142], [38, 130, 142], [31, 158, 137], [53, 183, 121], [109, 205, 89], [180, 222, 44], [253, 231, 37]];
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
  return { X, Y, W, Hh };
}

const label = (name, unit) => unit ? `${name} (${unit})` : name;

// series: [{x: [...], y: [...], name}], one x unit and one y unit
function linePlot(c, series, opt = {}) {
  const g = surface(c);
  if (!g) return;
  series = series.filter(s => s.y.length);
  if (!series.length) return;
  const all = (k) => series.flatMap(s => s[k]).filter(Number.isFinite);
  const xs = all("x"), ys = all("y");
  const sx = siScale(Math.max(...xs.map(Math.abs)), opt.xunit || ""), sy = siScale(Math.max(...ys.map(Math.abs)), opt.yunit || "");
  const xr = padRange(Math.min(...xs) / sx.k, Math.max(...xs) / sx.k, 0.02), yr = padRange(Math.min(...ys) / sy.k, Math.max(...ys) / sy.k);
  const P = { l: 62, r: series.length > 1 ? 120 : 18, t: 12, b: 40 };
  const f = frame(g, P, xr, yr, label(opt.xname || "x", sx.unit), label(opt.yname || (series.length === 1 ? series[0].name : "y"), sy.unit));
  const x = g.x;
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
    x.stroke();
    if (s.y.length <= 60) s.y.forEach((v, i) => { if (Number.isFinite(v)) { x.beginPath(); x.arc(f.X(s.x[i] / sx.k), f.Y(v / sy.k), 2.4, 0, 7); x.fill(); } });
    if (series.length > 1) { x.font = `12px ${cssVar("--ui")}`; x.fillRect(g.w - P.r + 10, P.t + 6 + k * 16, 14, 2); x.fillText(s.name, g.w - P.r + 30, P.t + 11 + k * 16); }
  });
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
