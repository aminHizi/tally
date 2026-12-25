"""English to Query using a language model: Claude, or Gemini on Google's free tier.

The model never writes SQL and never sees rows. It receives the names in the semantic model
and picks from them; the compiler then accepts or rejects the result exactly as it does for
the offline planner. No value from the data is sent unless the person ticked that column.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import time
from datetime import date
from typing import Literal

from pydantic import BaseModel, ValidationError

from . import store
from .model import Kind, Query, SemanticModel, TallyError
from .planner import Plan, check
from .planner import plan as read_offline

CLAUDE_MODEL = os.environ.get("TALLY_CLAUDE_MODEL", "claude-opus-5-6")
# Each has its own free allowance, so when one runs out the next one answers.
GEMINI_MODELS = [m.strip() for m in os.environ.get(
    "TALLY_GEMINI_MODEL", "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.7-flash").split(",")]


class Unavailable(TallyError):
    """The AI service could not be used. Says nothing about the question itself."""


class Busy(Unavailable):
    """A usage limit was reached or the service is overloaded: waiting helps."""


class Unusable(Exception):
    """The service replied, but not with something we can read. Worth one more try."""


SYSTEM = """You turn a question about data into a structured query over a semantic model.
Use only names that appear in the model. You cannot write SQL.

status "answer": the model can express the question. Fill `query`.
status "clarify": the question has several reasonable readings that give different numbers.
  Put one short question in `message` and up to 4 complete rephrasings in `options`.
status "beyond": the model has everything the question needs, but the query below can't express it. Examples:
  a median, a running total, the same month last year, the first or latest record of each customer, the days
  between two events, two percentages in one answer, comparing each one with the average. Leave `query` empty.
status "refuse": the model has nothing for part of the question, or it asks for a forecast,
  a cause, or a change to the data. Say in `message` which part, in plain words, and put up to 3
  complete questions this model can answer, as close as possible to what was asked, in `options`.

A query gives either figures or a list of records.

Records: set `records` to a table and leave `measures` empty. Use this whenever someone wants to see,
list, or get examples of the things themselves, or asks which ones meet a condition.
- "an example", "some", "a few": limit 10 unless a number is given. "All" or "which": no limit.
- "latest", "biggest": sort by a dimension of that table, with a limit.
- `columns`: only when particular details are asked for. Otherwise leave it empty to show them all.

Figures: set `measures`, and `group_by` to split them. On top of that, at most one of these four:
- `part`: "what percentage of accounts are frozen". Measure all accounts, and put the condition that
  picks the frozen ones in `part`, not in `filters`. Works per group too.
- `share`: true for each group's percentage of the total, such as "share of sales by channel".
- `change`: true for growth in percent since the period before. Needs a date group with a grain:
  comparing 2025 with 2024 is grain "year" with a date filter covering both years.
- `divide_by`: the first measure divided by this measure: "fees per transaction", "accounts per customer".
  The two may come from different tables, and `group_by` works as usual.
  An avg measure is the average per row of its own table: average account balance is per account. For
  the average per anything else, such as balance per customer, divide the total by the number of those.
`having` keeps only groups whose measure passes a limit: "customers with more than 3 accounts" is the
  number of accounts grouped by customer, with having gt 3, and `records` left empty.

`filters` keep rows by a value. For a name or value that isn't listed in the model, use it as typed.
`links` keep rows by whether something else exists for them: "customers without a loan" is
  owner customers, table loans, present false. `filters` inside a link limit which loans count,
  dates included. "Customers who have a card" is the same with present true.

Never drop a part of the question you cannot express; answer "beyond", refuse or clarify instead.
Never answer with a stand-in: if a word in the question only resembles a category value or a
column that measures something else, refuse and say what the data has instead.
Record any interpretation you made in `assumptions`, one short sentence each.
Dimension "date" is each table's own event date. Date ranges are half-open: gte the first
day, lt the day after the last. Set `grain` only when the answer should be split over time.
For "top N" figures, set sort and limit. `sort.by` can also be "share", "change" or "ratio".
Read past typing mistakes. Write for someone who has never seen a database."""

FEW = re.compile(r"\d|\b(an?|one|two|three|four|five|ten|twenty|few|some|couple|several|first|top"
                 r"|examples?|samples?)\b", re.I)

SPLIT = re.compile(r"\b(for|in|at|of|by) (each|every)\b|\bby (?!(more|less|over|under|at|the end)\b)[a-z]", re.I)

FOLLOW_UP = """The question before this one was answered with this query:
{query}
If the new question only makes sense as a continuation ("only in 2025", "by month instead",
"and for loans?"), start from that query, change only what was asked, and set `follow_up` to true.
Keep every part the new question doesn't mention, `sort`, `limit` and earlier filters included.
If it stands on its own, ignore the query above."""


class Reply(BaseModel):
    status: Literal["answer", "clarify", "beyond", "refuse"]
    query: Query | None = None
    message: str = ""
    options: list[str] = []
    assumptions: list[str] = []
    follow_up: bool = False


def describe(model: SemanticModel) -> str:
    lines = ["Tables, and what one row is:"]
    lines += [f"- {t.name}: one {t.noun}" for t in model.tables]
    lines.append("Measures:")
    # Where some references point at nothing, counting them would count customers who don't exist.
    broken = {r.id for r in model.relationships if r.unmatched_rows}
    lines += [f"- {m.name}: {m.label}" for m in model.measures
              if m.agg != "count_distinct" or f"{m.table}.{m.column}" not in broken]
    lines.append("Dimensions:")
    for d in model.dimensions:
        c = model.table(d.table).column(d.column)
        vals = f" values: {', '.join(c.values)}" if c.values and c.shared and not d.entity else ""
        lines.append(f"- {d.name} ({c.kind.value}): {d.label}{vals}")
    lines.append("Each row of the first table belongs to one row of the second:")
    lines += [f"- {r.table} -> {r.to_table}" + (f" ({r.role})" if r.role else "") for r in model.relationships]
    dated = [t.name for t in model.tables if t.date and t.column(t.date).kind is Kind.date]
    lines.append("Tables with an event date: " + ", ".join(dated))
    return "\n".join(lines)


KEYS = {"gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}


def key(planner: str) -> str | None:
    """From the environment, or saved from the settings page in the system's credential store."""
    return next((os.environ[k] for k in KEYS[planner] if os.environ.get(k)), None) or store.key(planner)


def has_key(planner: str) -> bool:
    return bool(key(planner))


def forced() -> bool:
    return os.environ.get("TALLY_PLANNER", "") in ("rules", "claude", "gemini")


def choose(demo: bool) -> str:
    """Which reader to use: "rules", "claude" or "gemini".

    A key lying around is not consent. Real data stays with the offline reader until someone picks an AI on the
    settings page or sets TALLY_PLANNER. The demo data is made up, so there a key is enough.
    """
    if forced():
        return os.environ["TALLY_PLANNER"]
    asked = store.settings().get("planner")
    if asked in ("claude", "gemini") and has_key(asked) or asked == "rules":
        return asked
    return next((p for p in ("claude", "gemini") if demo and has_key(p)), "rules")


class Claude:
    name = "claude"

    def __init__(self, client=None):
        import anthropic
        self.sdk = anthropic
        self.client = client or (anthropic.Anthropic(api_key=saved) if (saved := store.key("claude")) and not any(
            os.environ.get(k) for k in KEYS["claude"]) else anthropic.Anthropic())

    def reply(self, system: str, question: str, shape: type[BaseModel]) -> BaseModel:
        sdk = self.sdk
        try:
            r = self.client.beta.messages.parse(
                model=CLAUDE_MODEL, max_tokens=16000, output_format=shape, output_config={"effort": "medium"},
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": question}],
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            )
        except ValidationError:
            raise Unusable("the reply was not in the expected form") from None
        except sdk.AuthenticationError:
            raise Unavailable("Claude rejected the credentials. Check them, or use the offline planner.") from None
        except sdk.RateLimitError:
            raise Busy("Claude is busy right now. Try again in a minute.") from None
        except sdk.APIStatusError as e:
            raise Unavailable(f"Claude returned an error ({e.status_code}).") from None
        except sdk.APIConnectionError:
            raise Unavailable("Could not reach Claude. Check your connection.") from None
        if r.stop_reason != "end_turn" or r.parsed_output is None:
            raise Unusable(f"no usable reply ({r.stop_reason})")
        return r.parsed_output


class Gemini:
    name = "gemini"

    def __init__(self, client=None, models: list[str] | None = None):
        from google import genai
        from google.genai import errors, types
        self.errors, self.types = errors, types
        self.models = models or GEMINI_MODELS
        self.resting: dict[str, float] = {}  # models that ran out, and when to try them again
        try:
            self.client = client or genai.Client(api_key=key("gemini"), http_options=types.HttpOptions(timeout=30_000))
        except ValueError:
            raise Unavailable("No Gemini key found. Add one under Settings, or use the offline reader.") from None

    def reply(self, system: str, question: str, shape: type[BaseModel]) -> BaseModel:
        now, last = time.monotonic(), None
        for model in [m for m in self.models if self.resting.get(m, 0) <= now] or self.models[:1]:
            try:
                return self._reply(model, system, question, shape)
            except Busy as e:
                last = e
                self.resting[model] = time.monotonic() + 60
        raise last

    def _reply(self, model: str, system: str, question: str, shape: type[BaseModel]) -> BaseModel:
        timeouts, failures = network_errors()
        try:
            r = self.client.models.generate_content(
                model=model, contents=question,
                config=self.types.GenerateContentConfig(
                    system_instruction=system, response_mime_type="application/json",
                    response_json_schema=plain_schema(shape.model_json_schema())),
            )
        except self.errors.APIError as e:
            if e.code == 429:
                raise Busy("Gemini's free limit is used up for now. Wait a minute, or until tomorrow "
                           "if it keeps happening.") from None
            if e.code in (503, 504):
                raise Busy("Gemini is overloaded right now. Try again in a minute.") from None
            if e.code == 404 and len(self.models) > 1:
                raise Busy(f"Gemini no longer offers {model}.") from None
            if e.code in (401, 403) or "API key" in str(e.message):
                raise Unavailable("Gemini rejected the key. Check it under Settings.") from None
            raise Unavailable(f"Gemini returned an error ({e.code}).") from None
        except timeouts:
            raise Busy("Gemini took too long to reply. Try again in a minute.") from None
        except failures:
            raise Unavailable("Could not reach Gemini. Check your connection.") from None
        if not r.text:
            raise Unusable("the reply was empty")
        try:
            return shape.model_validate_json(r.text)
        except ValidationError:
            raise Unusable("the reply was not in the expected form") from None


def network_errors() -> tuple[tuple, tuple]:
    """Google's library moved from httpx to httpx2, and each has its own errors. Know whichever is installed."""
    found = []
    for name in ("httpx", "httpx2"):
        try:
            found.append(importlib.import_module(name))
        except ImportError:
            pass
    return (TimeoutError, *(m.TimeoutException for m in found)), (OSError, *(m.HTTPError for m in found))


def plain_schema(node):
    """Drops "title" and "default", which Google's schema support doesn't document."""
    if isinstance(node, list):
        return [plain_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for k, v in node.items():
        if k in ("properties", "$defs"):  # here the keys are names, not schema words
            out[k] = {name: plain_schema(x) for name, x in v.items()}
        elif k not in ("title", "default"):
            out[k] = plain_schema(v)
    return out


PROVIDERS = {"claude": Claude, "gemini": Gemini}


def plan(model: SemanticModel, question: str, today: date | None = None, provider=None,
         previous: Query | None = None) -> Plan:
    """Asks the AI. If it gives up, the offline reader gets a try: it only answers when it can
    account for every word, so it can rescue a question but never talk its way past a refusal.
    "beyond" means the data can answer it but this format can't: a job for the Wren layer."""
    try:
        p = _ask(model, question, today, provider, previous)
        problem = None
    except Unavailable:
        raise
    except TallyError as e:
        p, problem = None, e
    if p is None or p.status == "refuse":
        second = read_offline(model, question, today)
        if second.status == "answer":
            return second
    if problem:
        return Plan("beyond", message=str(problem))
    return p


def _ask(model: SemanticModel, question: str, today: date | None = None, provider=None,
         previous: Query | None = None) -> Plan:
    provider = provider or Claude()
    asked = f"Today is {(today or date.today()).isoformat()}.\nQuestion: {question}"
    if previous:
        # Only empty parts are left out: "highest first" is a default, and dropping it let the AI guess the order.
        said = {k: v for k, v in previous.model_dump(mode="json").items() if v not in (None, [], False)}
        asked = FOLLOW_UP.format(query=json.dumps(said)) + "\n\n" + asked
    system = f"{SYSTEM}\n\n{describe(model)}"
    problem = ""
    for attempt in range(2):
        try:
            reply = provider.reply(system, asked + (f"\nA previous attempt failed: {problem}" if problem else ""), Reply)
        except Unusable as e:
            problem = str(e)
            continue
        if reply.status != "answer":
            return Plan(reply.status, message=reply.message, options=reply.options[:4], planner=provider.name)
        if reply.query is None:
            problem = "the reply had no query"
            continue
        if reply.query.records and not (reply.query.sort or reply.follow_up or FEW.search(question)):
            reply.query.limit = None  # never cut a list short that nobody asked to be short
        if reply.query.records and reply.query.measures and reply.query.group_by:
            reply.query.records = None  # "customers with more than 3 accounts" is a grouped figure
        q = reply.query
        if attempt == 0 and SPLIT.search(question) and not (q.records or q.group_by):
            problem = ("the question seems to want one result for each of something, but `group_by` is empty. "
                       "Fill it if so. If one overall result is right, give the same query again")
            continue
        if re.search(r"\bfor (each|every)\b", question, re.I) and not (q.records or q.group_by or q.links):
            # Still one overall figure where the question plainly wants several: better to try another way.
            raise TallyError("I couldn't split that the way you asked.")
        result = check(model, Plan("answer", reply.query, assumptions=reply.assumptions, planner=provider.name))
        result.follow_up = bool(previous and reply.follow_up)
        if result.again:
            # An invented name, or parts that don't fit together. Say so once and let it choose again.
            problem = f"{result.message} Use only names in the model."
            continue
        return result
    raise TallyError(f"I couldn't turn that into a reliable query: {problem}.")
