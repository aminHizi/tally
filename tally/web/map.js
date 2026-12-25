// The tables as Tally understands them: many on the left, one on the right.
import { h, s } from "./dom.js";
import { number } from "./chart.js";

export function dataMap(model, picked) {
  const W = 136, H = 54, GX = 48, GY = 26;
  const depth = Object.fromEntries(model.tables.map((t) => [t.name, 0]));
  // Longest path from the left, bounded so a loop in the data can't run forever.
  for (let i = 0; i < model.tables.length; i++) {
    for (const r of model.relationships) if (r.table !== r.to_table) depth[r.to_table] = Math.min(model.tables.length, Math.max(depth[r.to_table], depth[r.table] + 1));
  }
  // Then move tables next to what they point at, so links don't pass behind other tables.
  for (const t of [...model.tables].sort((a, b) => depth[b.name] - depth[a.name])) {
    const next = model.relationships.filter((r) => r.table === t.name && r.to_table !== t.name).map((r) => depth[r.to_table] - 1);
    if (next.length) depth[t.name] = Math.max(depth[t.name], Math.min(...next));
  }
  const used = [...new Set(Object.values(depth))].sort((a, b) => a - b);
  const columns = used.map((d) => model.tables.filter((t) => depth[t.name] === d));
  const tall = Math.max(...columns.map((c) => c.length)), height = tall * (H + GY) + 8;
  const at = {};
  columns.forEach((col, x) => {
    const pull = (t) => {
      const ys = model.relationships.filter((r) => r.to_table === t.name && at[r.table]).map((r) => at[r.table].y);
      return ys.length ? ys.reduce((a, b) => a + b) / ys.length : 0;
    };
    if (x) col.sort((a, b) => pull(a) - pull(b));
    const top = (height - col.length * (H + GY) + GY) / 2;
    col.forEach((t, i) => { at[t.name] = { x: 4 + x * (W + GX), y: top + i * (H + GY) }; });
  });
  const svg = s("svg", { class: "map", viewBox: `0 0 ${columns.length * (W + GX) - GX + 8} ${height}`, role: "group", "aria-label": "Map of your tables",
    style: `min-width:${Math.min(940, columns.length * (W + GX))}px;max-width:${columns.length * (W + GX) * 1.2}px` });
  const edges = model.relationships.filter((r) => r.table !== r.to_table).map((r) => {
    const a = at[r.table], b = at[r.to_table];
    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, mid = Math.max(24, (x2 - x1) / 2);
    const el = s("path", { class: "edge", d: `M${x1},${y1}C${x1 + mid},${y1} ${x2 - mid},${y2} ${x2},${y2}` });
    svg.append(el);
    return { r, el };
  });
  const nodes = model.tables.map((t) => {
    const { x, y } = at[t.name];
    const g = s("g", { class: `node ${t.kind}`, tabindex: 0, role: "button", "aria-pressed": "false", "aria-label": `${t.name}, ${number(t.rows)} rows` });
    g.append(s("rect", { x, y, width: W, height: H, rx: 10 }),
      s("text", { x: x + 13, y: y + 23 }, t.name.length > 15 ? `${t.name.slice(0, 14)}…` : t.name),
      s("text", { class: "rows", x: x + 13, y: y + 41 }, `${number(t.rows)} rows`));
    svg.append(g);
    return { t, g };
  });
  let held = null;
  const light = (name) => {
    const near = new Set([name]);
    for (const { r, el } of edges) {
      const on = !!name && (r.table === name || r.to_table === name);
      if (on) near.add(r.table).add(r.to_table);
      el.classList.toggle("on", on);
      el.classList.toggle("faded", !!name && !on);
    }
    for (const { t, g } of nodes) {
      g.classList.toggle("on", t.name === name);
      g.classList.toggle("faded", !!name && !near.has(t.name));
      g.setAttribute("aria-pressed", String(t.name === held));
    }
  };
  for (const { t, g } of nodes) {
    const pick = () => { held = held === t.name ? null : t.name; light(held); picked(held); };
    g.addEventListener("pointerenter", () => light(t.name));
    g.addEventListener("pointerleave", () => light(held));
    g.addEventListener("click", pick);
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
  }
  return h("div", { class: "scroll" }, svg);
}
