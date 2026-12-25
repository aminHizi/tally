// Everything from the database is inserted as text, never as HTML.
export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v ?? "";
    else if (v !== false && v != null) el.setAttribute(k, v === true ? "" : v);
  }
  if (!el.className) el.removeAttribute("class");
  el.append(...kids.flat().filter((k) => k != null && k !== false && k !== ""));
  return el;
}

const NS = "http://www.w3.org/2000/svg";
export function s(tag, attrs = {}, text) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (text != null) el.textContent = text;
  return el;
}

const SHAPES = { tick: "M4 10.5l4 4 8-9", cross: "M5 5l10 10M15 5L5 15", down: "M5 8l5 5 5-5", plus: "M10 4v12M4 10h12" };
export function icon(name) {
  const svg = s("svg", { viewBox: "0 0 20 20", fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  svg.append(s("path", { d: SHAPES[name] }));
  return svg;
}
