import { barChart, lineChart, number, room, show } from "./chart.js";
import { h, icon } from "./dom.js";
import { dropZone, partsCard, readingCard } from "./files.js";
import { homePage } from "./home.js";
import { dataMap } from "./map.js";
import { diagram } from "./schema.js";
import { settingsPanel } from "./settings.js";
import { code, link, steps } from "./translate.js";

const main = document.getElementById("main");
const dialog = document.getElementById("dialog");
const live = document.getElementById("live");
const state = { sid: null, model: null, last: null, before: null, recent: [], schema: {}, settings: null };

async function api(path, body) {
  // The extra header is one that other websites can't send.
  const form = body instanceof FormData;
  const res = await fetch(`/api/${path}`, body && {
    method: "POST", headers: { "X-Tally": "1", ...(form ? {} : { "Content-Type": "application/json" }) }, body: form ? body : JSON.stringify(body),
  }).catch(() => { throw new Error("Tally isn't running any more. Start it again, then reload this page."); });
  const data = res.headers.get("content-type")?.startsWith("text/plain") ? await res.text() : await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something went wrong. Try again.");
  return data;
}

async function busy(button, label, work) {
  const before = button.textContent;
  button.disabled = true;
  button.textContent = label;
  try { return await work(); } finally { button.disabled = false; button.textContent = before; }
}

// -- Start -----------------------------------------------------------------------
function opened(m, name) {
  Object.assign(state, { sid: m.session, last: null, before: null, recent: [], schema: {} });
  setModel(m);
  name ? view(name) : landing();
}

/** The overview, unless something about the files has to be answered first. */
function landing() {
  const m = state.model;
  view(m.questions.some((q) => !q.confirmed) || m.book?.ambiguous.dates || m.book?.ambiguous.numbers || (!m.can.length && m.parts.length) ? "data" : "home");
}

function asForm(files, more = {}) {
  const body = new FormData();
  files.forEach((f) => body.append("files", f));
  Object.entries(more).forEach(([k, v]) => body.append(k, v));
  return body;
}

async function startView() {
  document.getElementById("source").textContent = "";
  if (location.hash) history.pushState(null, "", location.pathname);
  const start = await api("start");
  state.settings = start.settings;
  Object.assign(state, { sid: null, model: null });
  if (document.querySelector("nav:not([hidden])")) return;
  const error = h("p", { class: "note bad", role: "alert", hidden: true });
  const go = (button, path, body, then) => busy(button, "Reading your data…", async () => {
    error.hidden = true;
    try { opened(await api(path, body), then); } catch (e) { error.textContent = e.message; error.hidden = false; error.scrollIntoView({ block: "nearest" }); }
  });
  const books = start.books.length ? h("section", {}, h("h2", {}, "Your data"), h("div", { class: "books" }, start.books.map((b) => h("button", { class: "card", onclick: (e) => go(e.currentTarget.querySelector("strong"), `books/${b.id}`, null, "home") },
    h("strong", {}, b.name), h("span", { class: "muted small" }, `Updated ${new Date(b.updated).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })}`),
    h("span", { class: "muted small" }, b.files.length > 3 ? `${b.files.slice(0, 2).join(", ")} and ${b.files.length - 2} more` : b.files.join(", ")))))) : "";
  const drop = dropZone((files, button) => go(button, "books", asForm(files)), books ? "Add something new" : "Start with your own files",
    "Drop Excel or CSV files here, such as your till, shop or invoice exports. They stay on this computer.");
  const pg = h("input", { id: "in-postgres", type: "password", required: true, autocomplete: "off" });
  const db = h("input", { id: "in-duckdb", required: true, autocomplete: "off" });
  const line = (kind, label, input) => h("form", { onsubmit: (e) => { e.preventDefault(); go(e.target.querySelector("button"), "connect", { kind, location: input.value }); } },
    h("label", { class: "small", for: input.id }, label), input, h("button", {}, "Connect"));
  main.replaceChildren(
    h("div", { class: "welcome" }, h("h1", {}, "Know how your business is doing."),
      h("p", { class: "lead" }, "Add the files you already have. Tally shows your sales, best sellers and who owes you, and answers questions in plain English.")),
    error, books, drop,
    h("div", { class: "chips", style: "margin:0 0 28px" }, h("span", { class: "muted" }, "Just looking?"),
      h("button", { onclick: (e) => go(e.target, "connect", { kind: "shop" }, "home") }, "Open an example shop"),
      h("button", { onclick: (e) => go(e.target, "connect", { kind: "demo" }) }, "Open an example bank")),
    h("details", { class: "advanced" }, h("summary", {}, "Connect a database instead"),
      h("p", { class: "muted small", style: "margin-top:10px" }, "Read-only. A connection string stays in memory and is never saved, so you paste it again next time."),
      h("div", { class: "options" }, h("section", { class: "card" }, line("postgres", "Postgres or Supabase connection string", pg)),
        h("section", { class: "card" }, line("duckdb", "DuckDB file on this computer", db)))));
}

function addFiles() {
  const note = h("p", { class: "note bad", role: "alert", hidden: true });
  const zone = dropZone((files, button) => busy(button, "Reading your data…", async () => {
    try { setModel(await api(`books/${state.sid}/files`, asForm(files))); state.last = null; state.recent = []; dialog.close(); landing(); }
    catch (e) { note.textContent = e.message; note.hidden = false; }
  }), "Add or replace files", "A file with the same name replaces the old one. One with the same columns is added to it, for example next month's sales.");
  dialog.replaceChildren(zone, note, h("button", { onclick: () => dialog.close() }, "Cancel"));
  dialog.showModal();
}

async function settingsDialog() {
  state.settings ??= (await api("start")).settings;
  const sent = state.sid ? await api(`${state.sid}/sent`) : "";
  dialog.replaceChildren(...settingsPanel({ settings: state.settings, model: state.model, sent, api, close: () => dialog.close(),
    saved: async (now) => { state.settings = now; if (state.sid) { setModel(await api(`${state.sid}/model`)); state.before = null; } },
    share: async (columns) => { setModel(await api(`${state.sid}/share`, { columns })); return api(`${state.sid}/sent`); } }).filter(Boolean));
  dialog.showModal();
}

// -- Overview --------------------------------------------------------------------
async function homeView() {
  if (!main.querySelector(".tiles, .board")) main.replaceChildren(h("p", { class: "muted" }, "Working it out…"));
  let data;
  try { data = await api(`${state.sid}/home`); } catch (e) { main.replaceChildren(h("p", { class: "note bad", role: "alert" }, e.message)); return; }
  if (document.querySelector("nav [aria-current]")?.dataset.view !== "home") return;
  const show = (a, text) => { state.last = { a, text }; state.before = a.query ?? null; view("ask"); };
  main.replaceChildren(...homePage({ data, model: state.model, add: addFiles, check: () => view("data"),
    draw: (a, wide) => {
      room.width = wide ? 1180 : 560;
      try { return a.kind === "report" ? writtenResult(a, true) : result(a); } finally { room.width = 700; }
    },
    open: (c) => show(c.answer, c.question ?? c.title),
    ask: (text) => { state.asking = text; view("ask"); },
    drop: async (c) => { setModel(await api(`${state.sid}/saved/${c.id}/delete`, {})); homeView(); } }).filter(Boolean));
}

// -- Your data -------------------------------------------------------------------
function routeQuestion(q, after) {
  return h("div", { class: "item" }, h("p", {}, q.text),
    h("div", { class: "chips" }, q.choices.map((c) => h("button", {
      "aria-pressed": String(q.confirmed && c.suggested),
      class: q.confirmed && c.suggested ? "primary" : "",
      onclick: async () => {
        try {
          setModel(await api(`${state.sid}/route`, { table: q.table, to_table: q.to_table, route: c.route }));
          after();
        } catch (e) { live.textContent = e.message; }
      },
    }, c.text + (c.suggested && !q.confirmed ? " (suggested)" : "")))));
}

function dataView() {
  const m = state.model;
  // Star schemas are for whoever builds the reports, not for whoever runs the shop.
  document.querySelector('[data-view="schema"]').hidden = Boolean(m.sales || m.book);
  const open = m.questions.filter((q) => !q.confirmed);
  const links = h("div");
  const again = (work) => async (...x) => { try { setModel(await work(...x)); state.last = null; state.recent = []; dataView(); live.textContent = "Saved"; } catch (e) { problem.textContent = e.message; problem.hidden = false; } };
  const problem = h("p", { class: "note bad", role: "alert", hidden: true });
  const unlink = again((id, restore) => api(`${state.sid}/unlink`, { link: id, restore }));
  const showLinks = (table) => {
    const rs = m.relationships.filter((r) => !table || r.table === table || r.to_table === table);
    links.replaceChildren(
      h("h2", {}, table ? `Links of ${table}` : "Why the tables connect"),
      ...(rs.length ? rs.map((r) => h("div", { class: "item" }, h("div", {}, r.text), h("div", { class: "muted small" }, r.evidence),
        h("button", { class: "link small", onclick: () => unlink(r.id, false) }, "This isn't right")))
        : [h("p", { class: "muted" }, "No links found for this table.")]));
  };
  showLinks(null);
  main.replaceChildren(
    h("h1", {}, "What Tally understood"),
    h("p", { class: "muted" }, "Have a quick look. Everything else in Tally builds on this."), problem,
    m.book ? readingCard(m.book, { name: m.name, add: addFiles, remove: again((name) => { const f = new FormData(); f.append("name", name); return api(`books/${state.sid}/remove`, f); }),
      rename: again((name) => { const f = new FormData(); f.append("name", name); return api(`books/${state.sid}/name`, f); }),
      order: again((body) => api(`books/${state.sid}/order`, body)) }) : "",
    partsCard(m, again((part, column) => api(`${state.sid}/use`, { part, column }))),
    m.questions.length ? h("section", { class: "card" },
      h("h2", {}, open.length ? `${open.length} ${open.length === 1 ? "thing" : "things"} only you can decide` : "Your decisions"),
      h("div", { class: "two" }, m.questions.map((q) => routeQuestion(q, dataView))),
      !open.length && h("button", { class: "primary", style: "margin-top:12px", onclick: () => view("ask") }, "Start asking")) : "",
    m.tables.length < 2 ? "" : h("section", { class: "card" }, dataMap(m, showLinks),
      h("p", { class: "muted small", style: "margin:14px 0 0" }, h("span", { class: "key fact" }), "Things that happened", h("span", { class: "key", style: "margin-left:18px" }), "Who, what and where")),
    h("div", { class: m.tables.length < 2 ? "" : "two" },
      m.tables.length < 2 ? "" : h("section", { class: "card" }, links),
      h("div", {},
        m.findings.length ? h("section", { class: "card" }, h("h2", {}, "Problems found in the data"),
          h("ul", { class: "plain" }, m.findings.map((f) => h("li", {}, f.text)))) : "",
        m.rejected.length ? h("section", { class: "card" }, h("h2", {}, "Links Tally rejected"),
          h("p", { class: "muted small" }, "The values match, but the evidence isn't good enough."),
          h("ul", { class: "plain small" }, m.rejected.map((r) =>
            h("li", {}, `${r.table}.${r.column} to ${r.to_table}: ${(r.match_rate * 100).toFixed(0)}% match, but ${r.reason}.`,
              m.unlinked.includes(`${r.table}.${r.column}`) ? h("button", { class: "link", style: "margin-left:8px", onclick: () => unlink(`${r.table}.${r.column}`, true) }, "Link them again") : "")))) : "",
        m.book ? h("section", { class: "card" }, h("h2", {}, "Remove this data"), h("p", { class: "muted small" }, "Deletes Tally's copy, your choices and saved questions. Your own files aren't touched."),
          h("button", { class: "danger", onclick: () => confirmDelete() }, `Delete ${m.name}`)) : "",
        h("details", {}, h("summary", {}, "All figures and groupings"), h("div", { class: "chips", style: "margin-top:12px" },
          h("button", { onclick: () => view("schema") }, "Star or snowflake schema"), h("a", { class: "small", href: `/api/${state.sid}/model.yaml`, download: "model.yaml" }, "Download the data model (YAML)"))))));
}

function confirmDelete() {
  dialog.replaceChildren(h("h2", {}, `Delete ${state.model.name}?`), h("p", {}, "This can't be undone. Your own files stay where they are."),
    h("div", { class: "chips" }, h("button", { class: "danger", onclick: async () => { await api(`books/${state.sid}/delete`, {}); dialog.close(); view("start"); } }, "Delete"),
      h("button", { onclick: () => dialog.close() }, "Keep it")));
  dialog.showModal();
}

// -- Schema ----------------------------------------------------------------------
const SHAPES = {
  star: "Small lists are folded into what they describe, so everything is one step from the event.",
  snowflake: "Every list stays in its own table, the way your data is stored.",
};
const MARK = { key: "Key", link: "Link", measure: "Adds up", rate: "Averages", date: "Date", attribute: "Describes" };

async function schemaView() {
  const want = state.schema;
  let s;
  try {
    s = await api(`${state.sid}/schema?${new URLSearchParams({ shape: want.shape ?? "star", ...(want.fact && { fact: want.fact }) })}`);
  } catch (e) { main.replaceChildren(h("p", { class: "note bad", role: "alert" }, e.message)); return; }
  if (document.querySelector("nav [aria-current]")?.dataset.view !== "schema") return;  // moved on while it loaded
  const go = (change) => { Object.assign(state.schema, change); return schemaView(); };
  const decide = async (body, then = {}) => {
    try { setModel(await api(`${state.sid}/decide`, body)); await go(then); } catch (e) { live.textContent = e.message; }
  };
  const d = s.design;
  const left = s.left_out.length ? h("section", { class: "card" }, h("h2", {}, "Not in any diagram"),
    s.left_out.map((t) => h("div", { class: "item" }, h("p", {}, `No event points at ${t.title}.`),
      h("button", { onclick: () => decide({ about: "kind", table: t.name, value: "fact" }, { fact: t.name }) }, `Give ${t.title} a diagram`)))) : "";
  if (!d) {
    main.replaceChildren(h("h1", {}, "How your files connect"), h("p", { class: "muted" },
      "Tally found no table of events, such as payments or orders, so there is nothing to put in the middle. Choose one to start."), left);
    return;
  }
  const asks = [...s.routes.map((q) => ({ q, el: routeQuestion(q, schemaView) })), ...s.questions.map((q) => ({ q, el: h("div", { class: "item" }, h("p", {}, q.text),
    h("div", { class: "picks" }, q.choices.map((c) => h("button", {
      "aria-pressed": String(q.confirmed && c.suggested), class: q.confirmed && c.suggested ? "primary" : "",
      onclick: () => decide({ about: q.about, table: q.table, value: c.value }),
    }, h("span", {}, c.text + (c.suggested && !q.confirmed ? " (suggested)" : "")), c.effect && h("small", {}, c.effect))))) }))];
  const open = asks.filter((x) => !x.q.confirmed);
  const questions = asks.length ? h("section", { class: "card" },
    h("h2", {}, open.length ? `${open.length} ${open.length === 1 ? "question" : "questions"} before this is final` : "Your decisions"),
    h("div", { class: "two" }, asks.map((x) => x.el))) : "";
  const detail = h("section", { class: "card" });
  const describe = (id) => {
    const n = d.nodes.find((x) => x.id === id);
    if (!n) {
      detail.replaceChildren(h("h2", {}, "How it connects"),
        ...(d.links.length ? d.links.map((l) => h("div", { class: "item" }, h("div", {}, l.text), l.evidence.map((e) => h("div", { class: "muted small" }, e)))) : [h("p", { class: "muted" }, d.why)]));
      return;
    }
    detail.replaceChildren(h("h2", {}, n.title[0].toUpperCase() + n.title.slice(1)),
      n.folded.length ? h("p", { class: "muted" }, `Includes ${n.folded.join(" and ")}, folded in.`) : "",
      ...n.notes.map((x) => h("p", { class: "muted" }, x)),
      h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Column"), h("th", {}, "Used as"), h("th", {}, "Comes from"))),
        h("tbody", {}, n.fields.map((f) => h("tr", {}, h("td", {}, f.name), h("td", {}, h("span", { class: `key w-${f.what}` }), MARK[f.what]), h("td", { class: "muted" }, f.source)))))));
  };
  describe(null);
  main.replaceChildren(
    h("h1", {}, d.shape === "star" ? "Your star schema" : "Your snowflake schema"),
    h("p", { class: "muted" }, "One event in the middle, and everything that describes it around it."),
    h("div", { class: "chips", style: "margin:18px 0 20px" }, h("span", { class: "muted small" }, "Event"), s.facts.map((f) => h("button", {
      "aria-pressed": String(f.name === d.fact), class: f.name === d.fact ? "primary" : "", onclick: () => go({ fact: f.name }) }, f.title))),
    open.length ? questions : "",
    h("section", { class: "card" },
      h("div", { class: "bar-row" },
        h("div", {}, h("h2", { style: "margin:0" }, d.grain), h("p", { class: "muted small", style: "margin:4px 0 0" }, d.why)),
        d.stored === "snowflake" ? h("div", { class: "tabs", role: "group", "aria-label": "Shape" }, ["star", "snowflake"].map((x) =>
          h("button", { "aria-pressed": String(x === d.shape), onclick: () => go({ shape: x }) }, x === "star" ? "Star" : "Snowflake"))) : ""),
      diagram(d, describe),
      h("p", { class: "legend muted small" }, Object.entries(MARK).filter(([k]) => k !== "link" && d.nodes.some((n) => n.fields.some((f) => f.what === k))).map(([k, v]) => h("span", {}, h("span", { class: `key w-${k}` }), v)),
        h("span", {}, "Forked end: many rows. Plain end: one.")),
      h("p", { class: "muted small", style: "margin:8px 0 0" }, SHAPES[d.shape]),
      d.notes.map((n) => h("p", { class: "note warn" }, n))),
    h("div", { class: "answer", style: "margin-top:0" },
      h("div", {}, detail, checksCard(d.checks, "Checked on your data"), open.length ? "" : questions, left),
      h("section", { class: "translation card" }, h("div", { class: "head" }, h("h2", {}, "SQL to build it"), copyButton(d.sql)),
        code(d.sql.split("\n").map((text) => ({ kind: "", text: text || " " }))),
        h("p", { class: "muted small", style: "margin:10px 0 0" }, "Creates views only, so your tables stay as they are. Tally hasn't created anything: run this yourself in your database."))));
  live.textContent = `${d.shape} schema for ${d.fact} ready`;
}

function checksCard(checks, title) {
  return h("section", { class: "card proof" }, h("h2", {}, checks.every((c) => c.passed) ? title : "What didn't match"),
    h("ul", {}, checks.map((c) => h("li", { class: c.passed ? "" : "no" }, icon(c.passed ? "tick" : "cross"),
      h("div", {}, h("strong", {}, c.title), h("div", { class: "muted small" }, c.text))))));
}

function copyButton(text) {
  return h("button", { class: "quiet small", style: "margin:-5px -8px 0 0", onclick: async (e) => {
    const b = e.target;
    try { await navigator.clipboard.writeText(text); b.textContent = "Copied"; } catch { b.textContent = "Couldn't copy"; }
    setTimeout(() => { b.textContent = "Copy SQL"; }, 1600);
  } }, "Copy SQL");
}

// -- Ask -------------------------------------------------------------------------
function askView() {
  const out = h("div");
  const input = h("input", { id: "q", type: "text", maxlength: 500, autocomplete: "off", "aria-label": "Your question",
    placeholder: state.model.examples[0] ?? "Ask about your data" });
  const hint = h("p", { class: "muted small", style: "margin:20px 0 0" });
  const button = h("button", { class: "primary" }, "Ask");
  const ideas = h("div", { class: "chips" });
  let turn = 0;
  const run = (path, body, label) => busy(button, "Checking…", async () => {
    const mine = ++turn;
    out.setAttribute("aria-busy", "true");
    out.style.opacity = ".55";
    try {
      const a = await api(`${state.sid}/${path}`, body);
      if (mine !== turn) return;
      state.last = { a, text: label ?? a.question };
      input.value = state.last.text;
      if (a.status === "answer") state.before = a.query;  // null after an answer the AI wrote in SQL
      if (a.status === "answer") state.recent = [state.last, ...state.recent.filter((r) => r.text !== state.last.text)].slice(0, 5);
      draw();
      live.textContent = a.status === "answer" ? `Answer ready: ${a.reading}` : a.message;
    } catch (e) {
      out.replaceChildren(h("p", { class: "note bad", role: "alert" }, e.message));
    } finally { if (mine === turn) { out.removeAttribute("aria-busy"); out.style.opacity = ""; } }
  });
  const ask = (text, alone = false) => { input.value = text; return run("ask", { question: text, previous: alone ? null : state.before }, text); };
  const change = (query) => run("query", query);
  const draw = () => {
    if (state.last) out.replaceChildren(answerView(state.last.a, ask, change));
    // Only the AI readers can follow on from the question before.
    hint.textContent = state.before && state.model.planner !== "rules" ? "You can follow on from this answer, for example “only in 2025” or “by month instead”." : "";
    const recent = state.recent.filter((r) => r !== state.last);
    ideas.replaceChildren(h("span", { class: "muted small" }, recent.length ? "Recent" : "Try"),
      ...(recent.length ? recent.map((r) => h("button", { onclick: () => { state.last = r; state.before = r.a.query; input.value = r.text; draw(); } }, r.text))
        : state.model.examples.map((x) => h("button", { onclick: () => ask(x, true) }, x))));
  };
  main.replaceChildren(h("h1", {}, "What do you want to know?"),
    h("form", { class: "ask", onsubmit: (e) => { e.preventDefault(); if (input.value.trim()) ask(input.value.trim()); } }, input, button),
    ideas,
    state.model.planner === "gemini" ? h("p", { class: "muted small", style: "margin-top:12px" },
      "Your questions, and the names of tables, columns and categories, go to Google. On its free tier, Google may use them and people may read them. No rows or amounts are sent. See Settings for the exact text.") : "", hint, out);
  if (state.last) input.value = state.last.text;
  draw();
  input.focus();
  if (state.asking) { ask(state.asking, true); state.asking = null; }
}

/** One of the built-in reports, with the few things worth changing within reach. */
function reportView(a, ask) {
  const r = a.report, can = state.model.can;
  const change = async (update) => {
    try { state.last = { a: await api(`${state.sid}/report`, { ...r, ...update }), text: state.last.text }; view("ask"); }
    catch (e) { live.textContent = e.message; note.textContent = e.message; note.hidden = false; }
  };
  const note = h("p", { class: "note bad", role: "alert", hidden: true });
  const pick = (label, now, options, act) => {
    const el = h("select", { "aria-label": label }, options.map(([v, t]) => h("option", { value: v, selected: v === now }, t)));
    el.addEventListener("change", () => act(el.value));
    return h("label", {}, h("span", { class: "muted small" }, label), el);
  };
  const measures = [["sales", "Sales"], ["quantity", "Units sold"], ["orders", "Number of sales"], ["basket", "Average sale"], ["margin", "Margin"], ["tax", "Tax"], ["customers", "Customers"]].filter(([k]) => can.includes(k));
  const by = [["", "Just the total"], ["month", "Month"], ["week", "Week"], ["day", "Day"], ["year", "Year"], ["weekday", "Day of the week"], ["hour", "Hour"], ["item", "Product"], ["category", "Category"],
    ["customer", "Customer"], ["staff", "Staff member"], ["payment", "Payment type"], ["place", "Place"], ["currency", "Currency"]].filter(([k]) => !can.length || ["", "month", "week", "day", "year", "weekday"].includes(k) || can.includes(k));
  const times = periods();
  const now = r.period ? times.find(([, , p]) => p && p.start === r.period.start && p.end === r.period.end)?.[0] ?? "own" : "all";
  const controls = ["figure", "split"].includes(r.kind) && !r.against ? h("div", { class: "controls noprint" },
    pick("Show", r.measure, measures, (v) => change({ measure: v })),
    pick("By", r.by ?? "", by, (v) => change({ by: v || null, then: null, kind: v ? "split" : "figure", limit: null, lowest: false })),
    pick("When", now, [...times.map(([k, t]) => [k, t]), ...(now === "own" ? [["own", "As you asked"]] : [])], (v) => v !== "own" && change({ period: times.find(([k]) => k === v)[2] }))) : "";
  const open = (() => { try { return localStorage.getItem("sql") === "open"; } catch { return false; } })();
  const sql = h("details", { open }, h("summary", {}, "The SQL behind it"), h("div", { style: "margin-top:12px" }, copyButton(a.sql), code(a.lines)));
  sql.addEventListener("toggle", () => { try { localStorage.setItem("sql", sql.open ? "open" : "shut"); } catch { /* private window */ } });
  return h("div", { class: "answer alone" }, h("section", { class: "card" },
    h("div", { class: "head" }, h("p", { class: "said" }, a.reading), saveButton(a)), controls, note, writtenResult(a),
    a.assumptions.map((t) => h("p", { class: "note warn" }, t))), proof(a), h("section", { class: "card noprint" }, h("p", { class: "muted small", style: "margin:0" }, "One of Tally's own reports. No AI was involved."), sql));
}

/** Periods in the words people use, worked out from today. */
function periods() {
  const t = new Date(), y = t.getFullYear(), m = t.getMonth(), d = t.getDate();
  const iso = (a) => `${a.getFullYear()}-${String(a.getMonth() + 1).padStart(2, "0")}-${String(a.getDate()).padStart(2, "0")}`;
  const p = (a, b) => ({ start: iso(a), end: iso(b) });
  return [["all", "All dates", null], ["today", "Today", p(t, new Date(y, m, d + 1))], ["month", "This month", p(new Date(y, m, 1), new Date(y, m + 1, 1))],
    ["last", "Last month", p(new Date(y, m - 1, 1), new Date(y, m, 1))], ["days", "Last 90 days", p(new Date(y, m, d - 89), new Date(y, m, d + 1))],
    ["year", "This year", p(new Date(y, 0, 1), new Date(y + 1, 0, 1))], ["before", "Last year", p(new Date(y - 1, 0, 1), new Date(y, 0, 1))]];
}

/** Keeps a question on the overview. Words like "this month" keep moving with the calendar. */
function saveButton(a) {
  if (!state.model.book || !(a.report || a.query)) return "";
  const text = state.last?.text || a.question;
  return h("button", { class: "small noprint", onclick: async (e) => {
    const b = e.target;
    const rolling = a.question === text && /\b(this|last|past|previous|today|yesterday|ago)\b/i.test(text);
    try {
      setModel(await api(`${state.sid}/saved`, { title: rolling ? text : a.report ? a.reading : text, question: text, days: rolling ? "rolling" : "fixed", report: a.report ?? null, query: a.report ? null : a.query }));
      b.textContent = "On your overview"; b.disabled = true;
    } catch (x) { b.textContent = x.message; }
  } }, "Keep on overview");
}

function answerView(a, ask, change) {
  if (a.status === "clarify") {
    return h("div", { class: "answer alone" }, h("section", { class: "card" }, h("h2", {}, a.message),
      a.route_question ? routeQuestion(a.route_question, () => ask(a.question))
        : h("div", { class: "chips" }, a.options.map((o) => h("button", { onclick: () => ask(o, true) }, o)))));
  }
  if (a.status !== "answer") {
    return h("div", { class: "answer alone" }, h("section", { class: "card" },
      h("h2", {}, { withheld: "No number, because the checks failed", unavailable: "The AI service isn't available" }[a.status] ?? "I can't answer that"),
      h("p", {}, a.message),
      a.options?.length ? h("div", { class: "nearby" }, h("p", { class: "muted small" }, "You could ask instead"),
        h("div", { class: "chips" }, a.options.map((o) => h("button", { onclick: () => ask(o, true) }, o)))) : ""), a.checks ? proof(a) : "");
  }
  if (a.kind === "sql") return writtenView(a);
  if (a.kind === "report") return reportView(a, ask);
  const root = h("div", { class: "answer" },
    h("div", {}, h("section", { class: "card" }, h("div", { class: "head" }, h("p", { class: "eyebrow" }, "How Tally read it"), saveButton(a)),
      a.follow_up ? h("p", { class: "muted small", style: "margin:0 0 10px" }, "Continues from your last question. ",
        h("button", { class: "link", onclick: () => ask(a.question, true) }, "Read it on its own")) : "",
      reading(a, change), result(a),
      a.assumptions.map((t) => h("p", { class: "note warn" }, `Assumed: ${t}`))), proof(a)),
    translation(a));
  link(root);
  return root;
}

/** An answer whose SQL an AI wrote and Wren checked. It says so, because it was not calculated twice. */
function writtenView(a) {
  const root = h("div", { class: "answer" },
    h("div", {}, h("section", { class: "card" }, h("p", { class: "eyebrow" }, "What this calculates"),
      h("p", { class: "said" }, a.reading), writtenResult(a),
      h("p", { class: "note warn" }, "An AI wrote the SQL for this one, so it was calculated only once. Check that the sentence above is what you meant."),
      a.assumptions.map((t) => h("p", { class: "note warn" }, `Assumed: ${t}`))), proof(a)),
    h("section", { class: "translation card" },
      h("div", { class: "head" }, h("h2", {}, "From question to SQL"), copyButton(a.planned)),
      code(a.lines),
      h("p", { class: "muted small", style: "margin:10px 0 0" }, "An AI wrote this. Before running it, WrenAI replaced each table with its definition, which also tidies spellings."),
      h("details", { style: "margin-top:14px" }, h("summary", {}, "The exact SQL that ran"),
        code(a.planned.split("\n").map((text) => ({ kind: "", text }))))));
  return root;
}

function writtenResult(a, small = false) {
  if (!a.rows.length) return h("p", { class: small ? "muted" : "" }, a.report?.kind === "quiet" ? "Nobody. Everyone has bought since then." : a.report?.kind === "unpaid" ? "Nothing is unpaid." : "No records match.");
  if (small && ["quiet", "unpaid", "largest"].includes(a.report?.kind)) {
    return h("div", {}, h("p", { class: "muted small" }, a.reading), grid(a.columns, a.rows.slice(0, 6)), a.rows.length > 6 ? h("p", { class: "muted small", style: "margin:10px 0 0" }, `and ${number(a.rows.length - 6)} more`) : "");
  }
  if (a.rows.length === 1 && a.columns.length === 1) {
    return h("div", { class: "hero" }, a.rows[0][0] == null ? "No data" : value(a.columns[0], a.rows[0][0]));
  }
  const [first, second] = a.columns;
  const box = h("div"), page = h("div"), columns = a.columns.map((c, i) => ({ ...c, i }));
  const draw = (n) => page.replaceChildren(grid(a.columns, a.rows.slice(0, n)),
    n < a.rows.length ? h("button", { style: "margin-top:14px", onclick: () => draw(n + PAGE) }, `Show ${number(Math.min(PAGE, a.rows.length - n))} more`) : "");
  draw(PAGE);
  if (!small) box.append(h("div", { class: "bar-row" }, h("span", { class: "muted small" }, `${number(a.rows.length)} ${a.rows.length === 1 ? "row" : "rows"}`), tools(a, columns, [], (r, c) => r[c.i])));
  // One name and one figure per row reads well as a chart; anything wider is clearer as a table.
  if ((a.columns.length === 2 || a.report?.kind === "split" && !a.report.then) && ["text", "date"].includes(first.kind) && ["number", "percent"].includes(second.kind) && a.rows.length > 1 && a.rows.length <= (first.kind === "date" ? 400 : 30)) {
    const points = a.rows.map((r) => ({ name: r[0] == null ? "Unknown" : value(first, r[0]), value: r[1], row: r }));
    // Months ranked best to worst are bars. A line through them would run back in time.
    const inOrder = a.rows.every((r, i) => !i || String(a.rows[i - 1][0]) <= String(r[0]));
    box.append(first.kind === "date" && inOrder ? lineChart(points, second.label, null, (v) => value(second, v)) : barChart(points, second.label, null, (v) => value(second, v)));
  }
  if (!small || !box.childNodes.length) box.append(page);
  if (a.truncated) box.append(h("p", { class: "note warn" }, `Only the first ${number(a.rows.length)} rows are shown.`));
  return box;
}

const WHOLE = { sort: null, limit: null, having: [], share: false, change: false };
/** Growth only makes sense over time, so it goes when the split is no longer by date. */
const regrouped = (q, group) => ({ sort: null, limit: null, change: q.change && !!group.grain });

/** The question in coloured parts. Taking one out, or picking another grouping, asks again. */
function reading(a, change) {
  const without = (field, at) => {
    const q = structuredClone(a.query);
    q[field] = q[field].filter((_, i) => !at.includes(i));
    if (field === "group_by") Object.assign(q, WHOLE);
    return change(q);
  };
  const regroup = (current) => {
    const pick = h("select", { "aria-label": current ? "Change the grouping" : "Split by" },
      h("option", { value: "" }, current ?? "Split by…"), a.regroup.filter((r) => `by ${r.label}` !== current).map((r) => h("option", { value: JSON.stringify(r.group) }, `by ${r.label}`)));
    pick.addEventListener("change", () => pick.value && change({ ...a.query, group_by: [JSON.parse(pick.value)], ...regrouped(a.query, JSON.parse(pick.value)) }));
    return pick;
  };
  const drop = (what, act) => h("button", { type: "button", style: "position:relative;z-index:1", "aria-label": `Remove "${what}"`, title: "Remove", onclick: act }, icon("cross"));
  return h("div", { class: "reading" },
    a.pieces.map((p) => h("span", { class: `piece k-${p.kind}`, "data-kind": p.kind }, p.text,
      p.kind === "group" && a.regroup.length > 1 ? [icon("down"), regroup(p.text)] : "",
      p.kind === "group" ? drop(p.text, () => without("group_by", p.at)) : "",
      p.kind === "filter" ? drop(p.text, () => without(p.field, p.at)) : "")),
    !a.query.records && !a.query.group_by.length && a.regroup.length ? h("span", { class: "piece add" }, icon("plus"), "Split by", regroup(null)) : "");
}

/** One value, written the way its column should read. */
function value(c, v) {
  if (v == null) return "–";
  if (c.kind === "percent") return `${v.toLocaleString("en-US", { maximumFractionDigits: 1 })}%`;
  if (c.kind === "ratio") return number(Number(v.toPrecision(3)));
  if (c.kind === "date") return period(v, c.grain);
  return c.kind === "number" ? number(v) : String(v);
}

function grid(columns, rows, cell = value) {
  const num = (c) => (["number", "percent", "ratio"].includes(c.kind) ? "num" : "");
  return h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, columns.map((c) => h("th", { class: num(c) }, c.label)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, columns.map((c, i) => h("td", { class: num(c) }, cell(c, r[c.i ?? i], r))))))));
}

const PAGE = 100;
function records(a) {
  if (!a.rows.length) return h("p", {}, "No records match.");
  const box = h("div"), many = number(a.matched);
  const draw = (n) => box.replaceChildren(
    h("div", { class: "bar-row" }, h("span", { class: "muted small" }, a.rows.length < a.matched ? `${number(a.rows.length)} of ${many} records` : `${many} ${a.matched === 1 ? "record" : "records"}`),
      tools(a, a.columns.map((c, i) => ({ ...c, i })), [], (r, c) => r[c.i])),
    grid(a.columns, a.rows.slice(0, n)),
    n < a.rows.length ? h("button", { style: "margin-top:14px", onclick: () => draw(n + PAGE) }, `Show ${number(Math.min(PAGE, a.rows.length - n))} more`) : "");
  draw(PAGE);
  return box;
}

function result(a) {
  if (a.query.records) return records(a);
  const groups = a.columns.map((c, i) => ({ ...c, i })).filter((c) => c.role === "group");
  const measures = a.columns.map((c, i) => ({ ...c, i })).filter((c) => c.role === "measure");
  const keys = a.columns.map((c, i) => ({ ...c, i })).filter((c) => c.role !== "measure").map((c) => c.i);
  const derived = a.columns.map((c, i) => ({ ...c, i })).filter((c) => c.role === "derived");
  const main = derived.find((c) => c.asked);  // a percentage, ratio or growth leads when that was the question
  const behind = (row, k) => openRows(a, a.query.measures[k], row ? keys.map((i) => row[i]) : null);
  const box = h("div");
  if (!groups.length && main) {
    const whys = [...measures, ...derived.filter((c) => !c.asked)];
    box.append(h("div", { class: "hero" }, a.rows[0][main.i] == null ? "No data" : value(main, a.rows[0][main.i])),
      h("p", { class: "muted" }, whys.map((c) => `${c.label}: ${value(c, a.rows[0][c.i])}`).join(". ")),
      h("div", {}, measures.map((m, k) => h("button", { class: "link small", style: "margin-right:16px", onclick: () => behind(null, k) },
        measures.length > 1 ? `See the records behind ${m.label.toLowerCase()}` : "See the records"))));
    return box;
  }
  if (!groups.length) {
    box.append(h("div", { class: "figures" }, measures.map((m, k) => h("div", {},
      measures.length > 1 ? h("div", { class: "muted" }, m.label) : "",
      h("div", { class: "hero" }, a.rows[0][m.i] == null ? "No data" : number(a.rows[0][m.i])),
      h("button", { class: "link small", onclick: () => behind(null, k) }, "See the records")))));
    return box;
  }
  if (!a.rows.length) return h("p", {}, "No records match.");
  const names = duplicates(a, groups);
  const table = h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, groups.map((g) => h("th", {}, g.label)), [...measures, ...derived].map((m) => h("th", { class: "num" }, m.label)))),
    h("tbody", {}, a.rows.map((r) => h("tr", {}, groups.map((g) => h("td", {}, names(r, g))),
      measures.map((m, k) => h("td", { class: "num" }, r[m.i] == null ? "–"
        : h("button", { class: "link", title: "See the records", onclick: () => behind(r, k) }, number(r[m.i])))),
      derived.map((c) => h("td", { class: "num" }, value(c, r[c.i]))))))));
  const charts = h("div");
  if (groups.length === 1) {
    const g = groups[0];
    const say = main && ((v) => value(main, v));
    for (const [k, m] of (main ? [main] : measures).entries()) {
      if (!main && measures.length > 1) charts.append(h("h3", {}, m.label));
      const points = a.rows.map((r) => ({ name: names(r, g), value: r[m.i], row: r }));
      charts.append(g.kind === "date" ? lineChart(points, m.label, (p) => behind(p.row, k), say) : barChart(points, m.label, (p) => behind(p.row, k), say));
    }
    table.hidden = true;
    const tab = (text, on) => h("button", { type: "button", "aria-pressed": String(on), onclick: (e) => {
      charts.hidden = text !== "Chart";
      table.hidden = text === "Chart";
      e.target.parentNode.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === e.target)));
    } }, text);
    box.append(h("div", { class: "bar-row" }, h("div", { class: "tabs" }, tab("Chart", true), tab("Table", false)), tools(a, groups, [...measures, ...derived], names)));
  } else box.append(h("div", { class: "bar-row" }, h("span"), tools(a, groups, [...measures, ...derived], names)));
  box.append(charts, table);
  if (a.query.having.length) box.append(h("p", { class: "muted small", style: "margin:12px 0 0" }, `${number(a.rows.length)} ${a.rows.length === 1 ? "line passes" : "lines pass"} that limit.`));
  if (a.unknown) box.append(h("p", { class: "muted small", style: "margin:12px 0 0" }, a.unknown));
  if (a.truncated) box.append(h("p", { class: "note warn" }, `Only the first ${number(a.rows.length)} rows are shown.`));
  return box;
}

function tools(a, groups, measures, names) {
  return h("div", { class: "tools" }, h("button", { class: "quiet", onclick: () => {
    // A leading = + - or @ would run as a formula when a spreadsheet opens the file.
    const cell = (v) => { const t = String(v ?? ""); return `"${(typeof v === "string" && /^[=+\-@\t\r]/.test(t) ? `'${t}` : t).replaceAll('"', '""')}"`; };
    const text = [[...groups, ...measures].map((c) => cell(c.label)).join(","),
      ...a.rows.map((r) => [...groups.map((g) => cell(names(r, g))), ...measures.map((m) => cell(r[m.i]))].join(","))].join("\r\n");
    const url = URL.createObjectURL(new Blob(["\ufeff", text], { type: "text/csv" }));
    h("a", { href: url, download: `${(a.reading || a.question || "tally").replace(/[^\p{L}\p{N} -]+/gu, "").trim().slice(0, 60)}.csv` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } }, "Download for Excel"));
}

function translation(a) {
  return h("section", { class: "translation card" },
    h("div", { class: "head" }, h("h2", {}, "From question to SQL"),
      copyButton(a.sql)),
    code(a.lines),
    h("p", { class: "muted small", style: "margin:10px 0 18px" }, "This exact SQL ran. Tally's own code wrote it, not an AI."),
    h("h3", { style: "margin:0" }, "What each part does"), steps(a.steps));
}

function proof(a) {
  return h("section", { class: "card proof" }, h("h2", {}, a.checks.every((c) => c.passed) ? "What was checked" : "What didn't match"),
    h("p", { class: "muted small" }, "This shows nothing was lost or counted twice. The columns used are named beside the answer: check that they are the ones you mean."),
    h("ul", {}, a.checks.map((c) => h("li", { class: c.passed ? "" : "no" }, icon(c.passed ? "tick" : "cross"),
      h("div", {}, h("strong", {}, c.name), h("div", { class: "muted small" }, c.detail))))),
    a.trap ? h("div", { style: "margin-top:22px" }, h("h3", {}, "A mistake this avoided"),
      h("p", { class: "muted small" }, "Joining these tables directly repeats some records."),
      a.trap.items.map((t) => h("div", { class: "versus" },
        h("div", { class: "wrong" }, h("span", { class: "muted small" }, "A plain join says"), h("span", { class: "n" }, number(t.wrong))),
        h("div", {}, h("span", { class: "muted small" }, t.label), h("span", { class: "n" }, number(t.right)))))) : "");
}

/** Two customers can share a name. Show the id only when that happens. */
function duplicates(a, groups) {
  const seen = new Map();
  for (const g of groups) for (const r of a.rows) {
    const k = `${g.i}|${r[g.i]}`;
    if (!seen.has(k)) seen.set(k, new Set());
    if (a.columns[g.i - 1]?.role === "key") seen.get(k).add(r[g.i - 1]);
  }
  return (r, g) => {
    if (g.kind === "date") return period(r[g.i], g.grain);
    if (r[g.i] == null) return "Unknown";
    return seen.get(`${g.i}|${r[g.i]}`).size > 1 ? `${r[g.i]} (#${r[g.i - 1]})` : String(r[g.i]);
  };
}

function period(iso, grain) {
  if (iso == null) return "Unknown";
  const [y, m] = iso.split("-").map(Number);
  if (grain === "year") return String(y);
  if (grain === "quarter") return `Q${Math.ceil(m / 3)} ${y}`;
  const d = new Date(`${iso}T00:00:00`);
  return d.toLocaleDateString("en-GB", grain === "month" ? { month: "short", year: "numeric" } : { day: "numeric", month: "short", year: "numeric" });
}

async function openRows(a, measure, group) {
  dialog.replaceChildren(h("p", {}, "Loading records…"));
  dialog.showModal();
  const close = h("button", { onclick: () => dialog.close() }, "Close");
  try {
    const r = await api(`${state.sid}/rows`, { query: a.query, measure, group });
    dialog.replaceChildren(
      h("div", { class: "head" }, h("h2", {}, r.rows.length === r.limit ? `First ${r.limit} records from ${r.table}` : `${r.rows.length} records from ${r.table}`), close),
      h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, r.columns.map((c, i) => h("th", { class: typeof r.rows[0]?.[i] === "number" ? "num" : "" }, c)))),
        h("tbody", {}, r.rows.map((x) => h("tr", {}, x.map((v) => h("td", { class: typeof v === "number" ? "num" : "" }, v == null ? "–" : String(v)))))))));
  } catch (e) { dialog.replaceChildren(h("div", { class: "head" }, h("p", { class: "note bad" }, e.message), close)); }
}

// -- Shell -----------------------------------------------------------------------
function setModel(m) {
  state.model = m;
  const open = m.questions.filter((q) => !q.confirmed).length;
  const todo = document.getElementById("todo");
  todo.hidden = !open;
  todo.textContent = open;
  document.getElementById("source").textContent = `${m.name} · ${{ claude: "Questions read by Claude", gemini: "Questions read by Gemini" }[m.planner] ?? "Questions read on this computer"}`;
}

let going = false;
function view(name) {
  show(null);
  document.getElementById("nav").hidden = name === "start";
  // The browser's Back button goes to the page before, not out of Tally.
  if (state.sid && !going) history[location.hash === `#${state.sid}/${name}` ? "replaceState" : "pushState"](null, "", `#${state.sid}/${name}`);
  document.querySelectorAll("nav button").forEach((b) => b.toggleAttribute("aria-current", b.dataset.view === name));
  ({ start: startView, home: homeView, data: dataView, schema: schemaView, ask: askView })[name]();
  if (name !== "ask") scrollTo(0, 0);
}

document.getElementById("nav").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b) view(b.dataset.view);
});
document.getElementById("theme").addEventListener("click", () => {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  try { localStorage.setItem("theme", root.dataset.theme); } catch { /* private window: the choice lasts until reload */ }
});
addEventListener("keydown", (e) => {
  if (e.key === "/" && !/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName) && !dialog.open) {
    const q = document.getElementById("q");
    if (q) { e.preventDefault(); q.select(); }
  }
});
document.getElementById("brand").addEventListener("click", () => view("start"));
document.getElementById("settings").addEventListener("click", settingsDialog);
// A file dropped beside the target would otherwise replace the page.
for (const e of ["dragover", "drop"]) addEventListener(e, (x) => x.preventDefault());

// Back closes an open window first, as people expect, and only then leaves the page.
new MutationObserver(() => {
  if (dialog.open && !history.state?.dialog) history.pushState({ dialog: true }, "", location.href);
  else if (!dialog.open && history.state?.dialog) { closing = true; history.back(); }
}).observe(dialog, { attributeFilter: ["open"] });
let closing = false;
addEventListener("popstate", () => {
  if (closing) { closing = false; return; }
  if (dialog.open) { closing = false; dialog.close(); return; }
  const [sid, name] = location.hash.slice(1).split("/");
  if (sid !== (state.sid ?? "")) { location.reload(); return; }
  going = true;
  view(sid ? name || "home" : "start");
  going = false;
});

const [at, page] = location.hash.slice(1).split("/");
if (at) main.replaceChildren(h("p", { class: "muted" }, "Opening your data…"));
(at ? api(`${encodeURIComponent(at)}/model`).then((m) => opened(m, ["home", "data", "ask", "schema"].includes(page) ? page : "home")) : Promise.reject()).catch(() => view("start"));
