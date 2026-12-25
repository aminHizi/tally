// Who reads the questions, and exactly what they are told.
import { h } from "./dom.js";

const READERS = {
  rules: ["On this computer", "Nothing leaves this computer. Understands the everyday questions of a business, and says so when it doesn't."],
  gemini: ["Gemini, by Google", "Understands more ways of asking. There is a free plan, but on it Google may use what it receives and people may read it. Choose a paid plan for real customer data."],
  claude: ["Claude, by Anthropic", "Understands more ways of asking. Paid per question, by you, to Anthropic."],
};

export function settingsPanel({ settings, model, sent, api, saved, share, close }) {
  const error = h("p", { class: "note bad", role: "alert", hidden: true });
  const key = h("input", { type: "password", id: "ai-key", autocomplete: "off", placeholder: "Paste the key" });
  const keyRow = h("div", { hidden: true, style: "margin-top:14px" }, h("label", { class: "small", for: "ai-key" }, "Key"), key,
    h("p", { class: "muted small", style: "margin:6px 0 0" }, "Kept in this computer's own password store, not in a file."));
  let chosen = settings.planner;
  const show = () => { keyRow.hidden = chosen === "rules" || settings.keys[chosen]; };
  const form = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    error.hidden = true;
    try { await saved(await api("settings", { planner: chosen, key: key.value.trim() || null })); close(); }
    catch (x) { error.textContent = x.message; error.hidden = false; }
  } },
  h("fieldset", { disabled: settings.forced }, h("legend", {}, "Who reads your questions?"),
    Object.entries(READERS).map(([id, [name, text]]) => h("label", { class: "option" },
      h("input", { type: "radio", name: "planner", value: id, checked: id === chosen, onchange: () => { chosen = id; show(); } }),
      h("span", {}, h("strong", {}, name), h("span", { class: "muted small" }, text))))),
  settings.forced ? h("p", { class: "note warn" }, "This was fixed when Tally was started (TALLY_PLANNER).") : "",
  keyRow, error, h("div", { class: "chips", style: "margin-top:18px" }, h("button", { class: "primary", disabled: settings.forced }, "Save"), h("button", { type: "button", onclick: close }, "Cancel")));
  show();
  return [h("h2", {}, "Settings"), form, model && !model.demo ? privacy(model, sent, share) : ""];
}

function privacy(model, sent, share) {
  const text = h("pre", { class: "sent" }, sent);
  const boxes = model.categories.map((c) => h("label", { class: "option" },
    h("input", { type: "checkbox", value: c.column, checked: c.shared, onchange: async () => {
      text.textContent = await share(boxes.map((b) => b.querySelector("input")).filter((i) => i.checked).map((i) => i.value));
    } }), h("span", {}, h("strong", {}, c.column.replace(".", ": ").replaceAll("_", " ")),
      h("span", { class: "muted small" }, `${c.values.join(", ")}${c.count > c.values.length ? ` and ${c.count - c.values.length} more` : ""}`))));
  return h("section", { style: "margin-top:28px" }, h("h2", {}, "What an AI is told"),
    h("p", { class: "muted" }, "Only when you choose an AI above: your question, and the text below, which has the names of your tables and columns. No amounts, customers or other contents of your files, unless you tick a column."),
    boxes.length ? h("details", {}, h("summary", {}, "Let it see the values of a column"),
      h("p", { class: "muted small", style: "margin-top:10px" }, "It helps the AI use the right words. Never tick a column with people's names or notes."), boxes) : "",
    h("details", { open: true }, h("summary", {}, "The exact text"), text));
}
