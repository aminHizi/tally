// Adding files, and what a person can put right about how they were read.
import { h } from "./dom.js";

const TYPES = ".xlsx,.xlsm,.csv,.tsv,.txt,.xls";

/** A place to drop files, which is also a button. `send` gets the files. */
export function dropZone(send, title, text) {
  const pick = h("input", { type: "file", multiple: true, accept: TYPES, class: "hide", tabindex: "-1", "aria-hidden": "true" });
  const button = h("button", { type: "button", class: "primary", onclick: () => pick.click() }, "Choose files");
  const zone = h("section", { class: "card drop" }, h("h2", {}, title), h("p", { class: "muted" }, text), button, pick);
  pick.addEventListener("change", () => pick.files.length && send([...pick.files], button));
  for (const e of ["dragenter", "dragover"]) zone.addEventListener(e, (x) => { x.preventDefault(); zone.classList.add("over"); });
  for (const e of ["dragleave", "drop"]) zone.addEventListener(e, (x) => { x.preventDefault(); zone.classList.remove("over"); });
  zone.addEventListener("drop", (x) => x.dataTransfer.files.length && send([...x.dataTransfer.files], button));
  return zone;
}

/** What was done to the files, and the two things that can't be known from the file alone. */
export function readingCard(book, { name, order, remove, rename, add }) {
  const either = (text, now, yes, no, key) => h("div", { class: "item" }, h("p", {}, text),
    h("div", { class: "chips" }, [[yes, true], [no, false]].map(([label, value]) => h("button", {
      "aria-pressed": String(now === value), class: now === value ? "primary" : "", onclick: (e) => order({ [key]: value }, e.target) }, label))));
  return h("section", { class: "card" }, h("h2", {}, "Your files"),
    h("form", { class: "rename", onsubmit: (e) => { e.preventDefault(); rename(e.target.querySelector("input").value); } },
      h("label", { class: "small", for: "book-name" }, "Name"), h("input", { id: "book-name", value: name, maxlength: 60, required: true }), h("button", {}, "Rename")),
    h("ul", { class: "plain files" }, book.files.map((f) => h("li", { class: "bar-row", style: "margin:0" }, h("span", {}, f),
      book.files.length > 1 ? h("button", { class: "link small", onclick: () => remove(f) }, "Remove") : ""))),
    book.ambiguous.dates ? either("Is 03/04 the 3rd of April or the 4th of March?", book.options.day_first ?? null, "3 April", "4 March", "day_first") : "",
    book.ambiguous.numbers ? either("Is 1,234 more than a thousand, or a bit over one?", book.options.decimal_comma ?? null, "A bit over one", "More than a thousand", "decimal_comma") : "",
    book.notes.length ? h("details", { open: true }, h("summary", {}, "What Tally did when reading them"),
      h("ul", { class: "plain small" }, book.notes.map((n) => h("li", {}, n.text)))) : h("p", { class: "muted small" }, "They were read as they are. Nothing had to be put right."),
    h("div", { style: "margin-top:16px" }, h("button", { onclick: add }, "Add or replace files"),
      h("p", { class: "muted small", style: "margin:8px 0 0" }, "A file with the same name replaces the old one. One with the same columns is added to it.")));
}

/** Which column plays which part, in words an owner uses. */
export function partsCard(model, use) {
  if (!model.parts.length) return "";
  const nice = (c) => { const [t, col] = c.split("."); return `${col.replaceAll("_", " ")}${t === model.sales || !model.sales ? "" : ` (${t.replaceAll("_", " ")})`}`; };
  return h("section", { class: "card" }, h("h2", {}, model.can.length ? "Is this right?" : "Where are your sales?"),
    h("p", { class: "muted" }, model.can.length ? "Every report uses these columns. Change one if Tally picked wrongly."
      : "Tally couldn't tell by itself. Choose the sales figure first, then what else you have. The overview appears as soon as it knows the figure."),
    model.basis ? h("p", {}, h("strong", {}, model.basis)) : "",
    h("div", { class: "parts" }, model.parts.map((p) => {
      const pick = h("select", { id: `part-${p.part}` }, h("option", { value: "" }, "Not in my data"),
        p.options.map((o) => h("option", { value: o, selected: o === p.value }, nice(o))));
      pick.addEventListener("change", () => use(p.part, pick.value));
      return h("label", { for: `part-${p.part}` }, h("span", {}, p.label), pick);
    })));
}
