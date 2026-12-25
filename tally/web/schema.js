// Draws a star or a snowflake: the event in the middle, what describes it on both sides.
import { h, s } from "./dom.js";

const HEAD = 36, LINE = 22, GY = 26, MOST = 6;
const clip = (t, n) => (t.length > n ? `${t.slice(0, n - 1)}…` : t);
const avg = (xs) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : 0);

function shown(n) {
  const all = n.fields.filter((f) => f.what !== "link");
  return all.length > MOST ? [...all.slice(0, MOST - 1), { more: all.length - MOST + 1 }] : all;
}

/** Longest way from the event to each table, so a table sits outside everything that points at it. */
function depths(d) {
  const deep = Object.fromEntries(d.nodes.map((n) => [n.id, 0]));
  for (let i = 0; i < d.nodes.length; i++) {
    for (const l of d.links) if (l.target !== d.fact) deep[l.target] = Math.min(d.nodes.length, Math.max(deep[l.target], deep[l.source] + 1));
  }
  return deep;
}

/** Tables that link to each other stay on the same side. */
function sides(d, deep) {
  const group = Object.fromEntries(d.nodes.map((n) => [n.id, n.id]));
  const root = (x) => (group[x] === x ? x : root(group[x]));
  for (const l of d.links) if (l.source !== d.fact) group[root(l.source)] = root(l.target);
  const groups = Object.values(Object.groupBy(d.nodes.filter((n) => n.id !== d.fact), (n) => root(n.id)));
  const reach = (g) => Math.max(...g.map((n) => deep[n.id]));
  const right = [], left = [];
  for (const g of groups.sort((a, b) => reach(b) - reach(a) || b.length - a.length)) {
    (right.length <= left.length ? right : left).push(...g);
  }
  return { left, right };
}

export function diagram(d, picked) {
  const fact = d.nodes[0], deep = depths(d), far = Math.max(...Object.values(deep)) > 1;
  const W = far ? 178 : 216, GX = far ? 56 : 92;
  const size = Object.fromEntries(d.nodes.map((n) => [n.id, HEAD + shown(n).length * LINE + 14]));
  const columns = new Map([[0, [fact]]]);
  if (!far) {
    // A star: above, below, then both sides.
    const [top, bottom, ...rest] = d.nodes.length > 4 ? d.nodes.slice(1) : [null, null, ...d.nodes.slice(1)];
    if (top) columns.set(0, [top, fact, bottom]);
    const half = Math.ceil(rest.length / 2);
    columns.set(-1, rest.slice(half)).set(1, rest.slice(0, half));
  } else {
    const { left, right } = sides(d, deep);
    for (const [sign, list] of [[-1, left], [1, right]]) for (const n of list) {
      const x = sign * deep[n.id];
      columns.set(x, [...(columns.get(x) ?? []), n]);
    }
  }
  // A link that passes a column gets a free lane through it, so it never runs behind a table.
  const col = {};
  for (const [x, list] of columns) for (const n of list) col[n.id] = x;
  const steps = [];
  const lanes = d.links.map((l, i) => {
    const from = col[l.source], to = col[l.target], dir = Math.sign(to - from), via = [];
    for (let x = from + dir; dir && x !== to; x += dir) {
      const id = `lane ${i} ${x}`;
      size[id] = 4;
      columns.get(x).push({ id });
      via.push(id);
    }
    const path = [l.source, ...via, l.target];
    for (let k = 1; k < path.length; k++) steps.push({ source: path[k - 1], target: path[k] });
    return via;
  });
  const xs = [...columns.keys()].filter((x) => columns.get(x).length).sort((a, b) => a - b);
  const gap = (x) => (x === 0 ? GY + 34 : GY);
  const tall = (x) => columns.get(x).reduce((sum, n) => sum + size[n.id] + gap(x), -gap(x));
  const height = Math.max(...xs.map(tall)) + 8, at = {};
  for (const x of [...xs].sort((a, b) => Math.abs(a) - Math.abs(b))) {
    const pull = (n) => avg(steps.filter((l) => l.target === n.id && at[l.source]).map((l) => at[l.source].y + size[l.source] / 2));
    const col = x ? [...columns.get(x)].sort((a, b) => pull(a) - pull(b)) : columns.get(x);
    let y = 4 + (height - 8 - tall(x)) / 2;
    for (const n of col) { at[n.id] = { x: 4 + (x - xs[0]) * (W + GX), y, col: x }; y += size[n.id] + gap(x); }
  }
  const width = (xs.at(-1) - xs[0]) * (W + GX) + W + 8;
  const svg = s("svg", { class: "schema", viewBox: `0 0 ${width} ${height}`, role: "group", "aria-label": `${d.shape} schema`, style: `min-width:${width * .73}px;max-width:${width * 1.15}px;margin:auto` });

  // Spread the lines that leave or reach the same side of a box.
  const ports = {};
  const ends = d.links.map((l, i) => {
    const a = at[l.source], b = at[l.target], via = lanes[i].map((id) => at[id]), up = a.col === b.col;
    const side = up ? (b.y < a.y ? "top" : "bottom") : b.x > a.x ? "right" : "left";
    const back = { top: "bottom", bottom: "top", left: "right", right: "left" }[side];
    const e = { l, side, back, via };
    (ports[`${l.source}|${side}`] ??= []).push({ e, end: "from", to: via[0]?.y ?? b.y + size[l.target] / 2 });
    (ports[`${l.target}|${back}`] ??= []).push({ e, end: "to", to: via.at(-1)?.y ?? a.y + size[l.source] / 2 });
    return e;
  });
  for (const [k, list] of Object.entries(ports)) {
    const i = k.lastIndexOf("|"), id = k.slice(0, i), side = k.slice(i + 1), box = at[id];
    const step = Math.min(26, (size[id] - 24) / list.length);
    list.sort((p, q) => p.to - q.to).forEach((p, n) => {
      p.e[p.end] = side === "top" || side === "bottom"
        ? { x: box.x + W / 2, y: side === "top" ? box.y : box.y + size[id] }
        : { x: side === "left" ? box.x : box.x + W, y: box.y + size[id] / 2 + (n - (list.length - 1) / 2) * step };
    });
  }
  const edges = ends.map(({ l, side, via, from: a, to: b }) => {
    const up = side === "top" || side === "bottom", dir = side === "right" || side === "bottom" ? 1 : -1;
    const curve = (p, q) => `C${p.x + dir * GX / 2},${p.y} ${q.x - dir * GX / 2},${q.y} ${q.x},${q.y}`;
    const stops = [a, ...via.flatMap((v) => (dir > 0 ? [v, { x: v.x + W, y: v.y }] : [{ x: v.x + W, y: v.y }, v])), b];
    const line = up ? `M${a.x},${a.y}L${b.x},${b.y}` : `M${a.x},${a.y}` + stops.slice(1).map((q, k) => (k % 2 ? `L${q.x},${q.y}` : curve(stops[k], q))).join("");
    const fork = up ? `M${a.x - 7},${a.y}L${a.x},${a.y + dir * 13}L${a.x + 7},${a.y}` : `M${a.x},${a.y - 7}L${a.x + dir * 13},${a.y}L${a.x},${a.y + 7}`;
    const one = up ? `M${b.x - 6},${b.y - dir * 9}h12` : `M${b.x - dir * 9},${b.y - 6}v12`;
    const el = s("path", { class: "edge", d: line + fork + one });
    svg.append(el);
    return { l, el };
  });

  const nodes = d.nodes.map((n) => {
    const { x, y } = at[n.id], H = size[n.id];
    const g = s("g", { class: `node ${n.kind}`, tabindex: 0, role: "button", "aria-pressed": "false", "aria-label": `${n.title}, ${n.fields.length} columns` });
    g.append(s("rect", { class: "box", x, y, width: W, height: H, rx: 11 }),
      s("path", { class: "head-bg", d: `M${x + 1},${y + HEAD}v${-HEAD + 11}a10,10 0 0 1 10,-10h${W - 22}a10,10 0 0 1 10,10v${HEAD - 11}z` }),
      s("text", { class: "name", x: x + 14, y: y + 24 }, clip(n.title[0].toUpperCase() + n.title.slice(1), far ? 18 : 22)));
    shown(n).forEach((f, i) => {
      const cy = y + HEAD + 19 + i * LINE;
      if (f.more) { g.append(s("text", { class: "more", x: x + 32, y: cy + 5 }, `and ${f.more} more`)); return; }
      g.append(s("rect", { class: `dot w-${f.what}`, x: x + 14, y: cy - 5, width: 10, height: 10, rx: 3 }), s("text", { x: x + 32, y: cy + 5 }, clip(f.name, far ? 18 : 23)));
    });
    g.append(s("title", {}, n.notes.join(" ") || n.view));
    svg.append(g);
    return { n, g };
  });
  let held = null;
  const light = (id) => {
    const near = new Set([id]);
    for (const { l, el } of edges) {
      const on = !!id && (l.source === id || l.target === id);
      if (on) near.add(l.source).add(l.target);
      el.classList.toggle("on", on);
      el.classList.toggle("faded", !!id && !on);
    }
    for (const { n, g } of nodes) {
      g.classList.toggle("on", n.id === id);
      g.classList.toggle("faded", !!id && !near.has(n.id));
      g.setAttribute("aria-pressed", String(n.id === held));
    }
  };
  for (const { n, g } of nodes) {
    const pick = () => { held = held === n.id ? null : n.id; light(held); picked(held); };
    g.addEventListener("pointerenter", () => light(n.id));
    g.addEventListener("pointerleave", () => light(held));
    g.addEventListener("click", pick);
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
  }
  const box = h("div", { class: "scroll" }, svg);
  // On a narrow screen, start with the event in view.
  requestAnimationFrame(() => { box.scrollLeft = (at[fact.id].x + W / 2) / width * svg.getBoundingClientRect().width - box.clientWidth / 2; });
  return box;
}
