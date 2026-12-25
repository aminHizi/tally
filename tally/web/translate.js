// The question, its steps and its SQL, linked by colour. Pointing at one lights up the others.
import { h } from "./dom.js";

const WORDS = /('(?:[^']|'')*')|\b(CREATE OR REPLACE VIEW|EXTRACT|SELECT|FROM|LEFT JOIN|ON|WHERE|AND|OR|NOT|IN|IS|NULL|GROUP BY|ORDER BY|LIMIT|UNION ALL|AS|DESC|ASC|SUM|COUNT|AVG|MIN|MAX|DISTINCT|COALESCE|CASE|WHEN|THEN|END|OVER|PARTITION BY|LAG|NULLIF|ABS|INTERVAL|FALSE|CAST|DATE_TRUNC|DATE|UPPER|TRIM)\b/g;

function line(text) {
  const out = [];
  let at = 0;
  for (const m of text.matchAll(WORDS)) {
    out.push(text.slice(at, m.index), h(m[1] ? "i" : "b", {}, m[0]));
    at = m.index + m[0].length;
  }
  return [...out, text.slice(at)];
}

export function code(lines) {
  return h("div", { class: "code", tabindex: 0, role: "group", "aria-label": "SQL" },
    h("ol", {}, lines.map((l, i) => h("li", { class: l.kind ? `k-${l.kind}` : null, "data-kind": l.kind, style: `--i:${i}` }, line(l.text)))));
}

/** Lights up every part of `root` that belongs to one kind. A click keeps it lit. */
export function link(root) {
  let held = null;
  const light = (kind) => {
    root.querySelectorAll("[data-kind]").forEach((el) => el.classList.toggle("on", !!kind && el.dataset.kind === kind));
    root.querySelectorAll(".steps button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.kind === held)));
    root.querySelector(".code")?.classList.toggle("lit", !!kind);
  };
  const of = (e) => e.target.closest?.("[data-kind]")?.dataset.kind || null;
  root.addEventListener("pointerover", (e) => light(of(e) || held));
  root.addEventListener("pointerleave", () => light(held));
  root.addEventListener("focusin", (e) => light(e.target.matches(":focus-visible") ? of(e) || held : held));
  root.addEventListener("focusout", () => light(held));
  root.addEventListener("click", (e) => {
    const step = e.target.closest(".steps button");
    if (!step) return;
    held = held === step.dataset.kind ? null : step.dataset.kind;
    light(held);
    if (held) {
      const box = root.querySelector(".code"), first = box.querySelector(`li[data-kind="${held}"]`);
      first?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  });
}

export function steps(list) {
  return h("ol", { class: "steps" }, list.map((s, i) => h("li", { style: `--i:${i}` },
    h("button", { class: `k-${s.kind}`, "data-kind": s.kind, "aria-pressed": "false" },
      h("span", { class: "dot" }), h("strong", {}, s.title), h("span", { class: "muted" }, s.text)))));
}
