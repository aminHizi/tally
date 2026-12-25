// The first page: how the business is doing, without having to ask.
import { h, icon } from "./dom.js";

/** This period's figure, and how it compares with the same days before. */
function tile(c, open) {
  const [now, before] = c.answer.rows.map((r) => r[1]);
  const partial = c.answer.assumptions.some((t) => t.startsWith("Your data starts on"));
  const change = before && !partial ? ((now - before) / Math.abs(before)) * 100 : null;
  const flat = change != null && Math.abs(change) < 0.05;
  return h("button", { class: "card tile", onclick: open },
    h("span", { class: "muted" }, c.title),
    h("span", { class: "hero" }, money(now)),
    h("span", { class: "small muted" }, change == null ? (partial ? "Your data doesn't go back far enough to compare" : `${money(before)} in the same days before`)
      : [h("strong", { class: flat ? "" : change > 0 ? "up" : "down" }, flat ? "The same" : `${change > 0 ? "▲" : "▼"} ${Math.abs(change).toFixed(1)}%`),
        ` against ${money(before)} in ${short(c.answer.rows[1][0])}`]));
}

const short = (t) => t.replace(/^(\d+) (\S+) (\d+) to (\d+) \2 \3$/, "$1–$4 $2 $3");
const money = (v) => (v == null ? "–" : v.toLocaleString("en-US", { maximumFractionDigits: Number.isInteger(v) ? 0 : 2, minimumFractionDigits: Number.isInteger(v) ? 0 : 2 }));

/** What someone should know before trusting this page: said once, at the top, not hidden inside each card. */
function worthKnowing(data, model) {
  const files = (model.book?.notes ?? []).filter((n) => ["apart", "overlap", "alike", "unreadable", "headings", "currency", "dates", "pivot"].includes(n.kind)).map((n) => n.text);
  const cards = data.cards.flatMap((c) => c.answer.assumptions ?? []).filter((t) => !/^(Sales here are|That is|The last|Products are valued|Counted as unpaid|Counted back|Sales without|Others share|Your data starts|[\d,.]+ of it is|[\d,.]+ of refunds)|isn't over yet|no (item|customer|category) in the data/.test(t));
  const refused = data.cards.filter((c) => c.answer.status === "withheld").map((c) => `'${c.title}' isn't shown, because its checks failed.`);
  const refunds = data.cards.some((c) => c.answer.assumptions?.some((t) => t.includes("of refunds is taken off"))) ? ["Refunds are taken off the sales."] : [];
  const all = [...new Set([...refused, ...refunds, ...files, ...cards])];
  return all.length ? h("details", { class: "card knowing", open: true }, h("summary", {}, "Worth knowing"), h("ul", { class: "plain small" }, all.map((t) => h("li", {}, t)))) : "";
}

export function homePage({ data, model, draw, open, drop, ask, add, check }) {
  const card = (c, extra) => h("section", { class: `card ${c.size === "wide" ? "wide" : ""}` },
    h("div", { class: "head" }, h("h2", {}, c.title), extra,
      c.answer.status === "answer" && h("button", { class: "link small noprint", "aria-label": `Open ${c.title}`, onclick: () => open(c) }, "Open")),
    c.answer.status === "answer" ? draw(c.answer, c.size === "wide") : h("p", { class: "muted" }, c.answer.message));
  const tiles = data.cards.filter((c) => c.size === "tile"), rest = data.cards.filter((c) => c.size !== "tile");
  const q = h("input", { type: "text", maxlength: 500, autocomplete: "off", "aria-label": "Your question", placeholder: "Ask anything, for example: best sellers last month" });
  return [
    h("div", { class: "bar-row" }, h("div", {}, h("h1", {}, model.name),
      model.book ? h("p", { class: "muted", style: "margin:0" }, `Updated ${new Date(model.book.updated).toLocaleString("en-GB", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" })}`) : ""),
    h("div", { class: "chips noprint" }, model.book ? h("button", { onclick: add }, "Add newer files") : "", h("button", { onclick: () => print() }, "Print or save as PDF"))),
    h("form", { class: "ask noprint", onsubmit: (e) => { e.preventDefault(); if (q.value.trim()) ask(q.value.trim()); } }, q, h("button", { class: "primary" }, "Ask")),
    h("div", { class: "chips noprint", style: "margin-bottom:26px" }, model.examples.map((x) => h("button", { onclick: () => ask(x) }, x))),
    tiles.length ? h("div", { class: "tiles" }, tiles.map((c) => tile(c, () => open(c)))) : "",
    model.basis && tiles.length ? h("p", { class: "muted small basis" }, model.basis, " ", h("button", { class: "link", onclick: check }, "Change")) : "",
    worthKnowing(data, model),
    data.saved.length ? h("h2", { style: "margin-top:8px" }, "Saved by you") : "",
    data.saved.length ? h("div", { class: "board" }, data.saved.map((c) => card(c, h("button", { class: "quiet icon noprint", "aria-label": `Remove ${c.title}`, title: "Remove", onclick: () => drop(c) }, icon("cross"))))) : "",
    data.saved.length && rest.length ? h("h2", {}, "Reports") : "",
    h("div", { class: "board" }, rest.map((c) => card(c))),
    !data.cards.length && !data.saved.length ? h("section", { class: "card" }, h("h2", {}, "Nothing to show here yet"),
      h("p", { class: "muted" }, "Tally makes this page from a list of sales or invoices, and couldn't tell which columns hold them."),
      model.parts.length ? h("button", { class: "primary", style: "margin-top:12px", onclick: check }, "Choose the columns") : "") : "",
  ];
}
