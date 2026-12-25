import { s } from "./dom.js";

const tip = document.getElementById("tip");

export const number = (v) => v.toLocaleString("en-GB", Number.isInteger(v) ? {} : { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const compact = (v) => Math.abs(v) < 10000 ? v.toLocaleString("en-GB") : v.toLocaleString("en-GB", { notation: "compact", maximumFractionDigits: 1 });

export function show(text, x = 0, y = 0) {
  tip.hidden = !text;
  if (!text) return;
  tip.textContent = text;
  tip.style.left = `${Math.min(x + 12, innerWidth - tip.offsetWidth - 8)}px`;
  tip.style.top = `${Math.max(8, y - tip.offsetHeight - 10)}px`;
}

function pressable(el, act) {
  el.addEventListener("click", act);
  el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); act(); } });
}

function ticks(lo, hi, n = 4) {
  const raw = (hi - lo || 1) / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((k) => k * mag).find((k) => k >= raw);
  const out = [];
  for (let t = Math.floor(lo / step) * step; t < hi + step; t += step) out.push(+t.toPrecision(12));
  return out;
}

// Drawn close to its real width, so text stays readable on a phone.
export const room = { width: 700 };
const drawn = () => (innerWidth < 640 ? 340 : room.width);
const clip = (t, n) => (t.length > n ? `${t.slice(0, n - 1)}…` : t);

/** Horizontal bars, value at the tip. Beyond 20 rows the table carries the rest. */
export function barChart(points, label, open, say = number) {
  const some = points.filter((p) => p.value != null), shown = some.slice(0, 20);
  const wrap = document.createElement("div");
  const W = drawn(), row = 36, longest = Math.max(4, ...shown.map((p) => p.name.length));
  const left = Math.min(W * 0.36, longest * 9 + 16), right = W < 500 ? 84 : 110;
  const lo = Math.min(0, ...shown.map((p) => p.value)), hi = Math.max(0, ...shown.map((p) => p.value));
  const x = (v) => left + ((v - lo) / (hi - lo || 1)) * (W - left - right);
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${shown.length * row}`, role: "group", "aria-label": label });
  shown.forEach((p, i) => {
    const y = i * row, a = x(Math.min(0, p.value)), w = Math.abs(x(p.value) - x(0));
    const g = s("g", { class: "row", tabindex: 0, role: open ? "button" : "img", "aria-label": `${p.name}: ${say(p.value)}${open ? ". See the records" : ""}` });
    g.append(s("rect", { class: "hit", x: 0, y, width: W, height: row, rx: 6 }));
    g.append(s("text", { class: "name", x: left - 12, y: y + 23, "text-anchor": "end" }, clip(p.name, W < 500 ? 14 : 28)));
    const r = Math.min(4, w), top = y + 6, bh = 24;
    // Rounded at the data end only, square on the baseline.
    g.append(s("path", { class: "bar", d: p.value >= 0
      ? `M${a},${top}h${w - r}q${r},0 ${r},${r}v${bh - 2 * r}q0,${r} ${-r},${r}h${r - w}z`
      : `M${a + w},${top}h${r - w}q${-r},0 ${-r},${r}v${bh - 2 * r}q0,${r} ${r},${r}h${w - r}z` }));
    g.append(s("text", { class: "val", x: x(Math.max(0, p.value)) + 8, y: y + 23 }, say(p.value)));
    g.addEventListener("pointermove", (e) => show(`${p.name}: ${say(p.value)}`, e.clientX, e.clientY));
    g.addEventListener("pointerleave", () => show(null));
    if (open) pressable(g, () => { show(null); open(p); });
    else g.style.cursor = "default";
    svg.append(g);
  });
  wrap.append(svg);
  if (some.length > shown.length) {
    const note = document.createElement("p");
    note.className = "muted small";
    note.textContent = `Showing 20 of ${some.length}. The table has the rest.`;
    wrap.append(note);
  }
  return wrap;
}

export function lineChart(points, label, open, say = number) {
  const pts = points.filter((p) => p.value != null && p.name !== "Unknown");
  if (pts.length < 2) return barChart(points, label, open, say);
  const W = drawn(), H = 290, L = 64, R = 24, T = 16, B = 32;
  const all = pts.map((p) => p.value), ts = ticks(Math.min(0, ...all), Math.max(...all));
  const lo = ts[0], hi = ts.at(-1);
  // Position by date, so a month with no records leaves a visible space.
  const when = pts.map((p) => Date.parse(p.row.find((v) => typeof v === "string" && /^\d{4}-\d\d-\d\d$/.test(v))));
  const x = (i) => L + ((when[i] - when[0]) / (when.at(-1) - when[0])) * (W - L - R);
  const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${label}, ${pts[0].name} to ${pts.at(-1).name}. The table below lists every value.` });
  for (const t of ts) {
    svg.append(s("line", { class: "grid", x1: L, x2: W - R, y1: y(t), y2: y(t) }));
    svg.append(s("text", { x: L - 8, y: y(t) + 4, "text-anchor": "end" }, compact(t)));
  }
  const every = Math.ceil(pts.length / (W < 500 ? 2.5 : 7));
  pts.forEach((p, i) => {
    if (i % every === 0) svg.append(s("text", { x: x(i), y: H - 8, "text-anchor": i ? "middle" : "start" }, p.name));
  });
  svg.append(s("path", { class: "path", d: pts.map((p, i) => `${i ? "L" : "M"}${x(i)},${y(p.value)}`).join("") }));
  const cross = s("line", { class: "cross", y1: T, y2: H - B, visibility: "hidden" });
  const dot = s("circle", { class: "point", r: 5, cx: x(pts.length - 1), cy: y(all.at(-1)) });
  svg.append(cross, dot);
  let at = pts.length - 1;
  svg.addEventListener("pointermove", (e) => {
    const box = svg.getBoundingClientRect(), px = ((e.clientX - box.left) / box.width) * W;
    at = pts.reduce((best, _, i) => (Math.abs(x(i) - px) < Math.abs(x(best) - px) ? i : best), 0);
    cross.setAttribute("x1", x(at)); cross.setAttribute("x2", x(at)); cross.setAttribute("visibility", "visible");
    dot.setAttribute("cx", x(at)); dot.setAttribute("cy", y(pts[at].value));
    show(`${pts[at].name}: ${say(pts[at].value)}`, e.clientX, e.clientY);
  });
  svg.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); show(null); });
  if (open) {
    svg.style.cursor = "pointer";
    svg.addEventListener("click", () => { show(null); open(pts[at]); });
  }
  return svg;
}
