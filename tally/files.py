"""Spreadsheets and exports, as people really have them, turned into clean tables.

Real files have titles above the header, a total at the bottom, "£1,234.50" typed as text and dates that
could be either 3 April or 4 March. Every repair is reported in words: a silent guess would become a wrong
number later. Everything is loaded as text first, so one odd value can't change how a column is read.
"""
from __future__ import annotations

import csv
import io
import re
import tempfile
import unicodedata
import warnings
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

import duckdb

from .model import TallyError

EMPTY = ("", "-", "--", "n/a", "#n/a", "na", "null", "none", "nan", "nil", "#ref!", "#value!", "#div/0!", "?")
_PERIOD = (r"((daily|weekly|monthly|day|week|month|q[1-4]|year|jan\w*|feb\w*|mar\w*|apr\w*|may|june?|july?|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*"
           r"|20\d\d)( \d+)? )")
TOTAL = (rf"{_PERIOD}?(grand |report |sub ?-?)?(total|totals|totaal|totale|gesamt|summe|suma|somme|sum)( general| geral|e)?"
         r"( (sales|amount|due|revenue|takings|net|gross|for|the|day|week|month|year|period|paid|owed|ttc|ht))*( ?\([^)]{1,12}\))?\s*:?")
GROUP_TOTAL = r"(sub ?-?)?total (for |of )?.+|.+ (sub)?total"
# Files that share a name and columns but must never be added to the sales.
APART = {"return", "returns", "refund", "refunds", "credit", "credits", "cancelled", "canceled", "void", "voided", "target", "targets", "budget",
         "forecast", "quote", "quotes", "draft", "drafts", "expense", "expenses", "purchase", "purchases", "cost", "costs", "tax", "archive"}
NOISE = set("""export exports exported report reports final copy data list new version file sheet download all full table
 jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june july august september october
 november december q1 q2 q3 q4 week month year""".split())
CODES = {"phone", "tel", "telephone", "mobile", "fax", "zip", "postcode", "postal", "iban", "bic", "ean", "barcode"}
NATIVE_NUMBER, NATIVE_DATE = "\x01", "\x02"  # cells Excel already stores as a number or a date need no guessing
MAX_UNPACKED = 700 * 1024 * 1024
SHARE = 0.90  # of the filled cells must fit before a column counts as numbers or dates


@dataclass
class Options:
    """What only a person can settle. None means Tally decides and says so."""
    day_first: bool | None = None
    decimal_comma: bool | None = None


@dataclass
class Loaded:
    tables: list[str] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    ambiguous_dates: bool = False
    ambiguous_numbers: bool = False


@dataclass
class Sheet:
    source: str  # what the person calls it: "sales.xlsx, sheet Orders"
    table: str
    raw: str  # the staging table, all text, columns c0..cn plus _row
    width: int
    comma: bool = False  # separated by semicolons, which goes with decimal commas
    title: str = ""  # what stood above the column names
    pivot: list[str] | None = None  # the label columns of a sheet that had a column per month


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _s(text) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def tidy(name: str) -> str:
    """A column or table name people can also type: 'Montant payé (€)' becomes montant_paye."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", str(name)) if not unicodedata.combining(c))
    bare = re.sub(r"([a-z])([A-Z])", r"\1_\2", bare).replace("%", " percent ").replace("#", " number ")
    return re.sub(r"[\W_]+", "_", bare.casefold()).strip("_")


def table_name(text: str) -> str:
    """'Sales export 2025-12 (1)' is still sales."""
    ws = [w for w in tidy(text).split("_") if w and not w.isdigit() and w not in NOISE]
    return "_".join(ws) or tidy(text) or "table"


def _noise(text: str) -> bool:
    return all(w.isdigit() or w in NOISE for w in tidy(text).split("_") if w)


def load(files: list[tuple[str, bytes]], options: Options | None = None, into: str = ":memory:"):
    """Reads files into a new DuckDB database. Returns the open connection and what was done."""
    con, options, out = duckdb.connect(into), options or Options(), Loaded()
    sheets: list[Sheet] = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in files:
            kind = Path(name).suffix.lower()
            if kind in (".xlsx", ".xlsm"):
                sheets += _workbook(con, name, data, len(sheets), out)
            elif kind in (".csv", ".txt", ".tsv"):
                sheets += _text(con, name, data, len(sheets), tmp)
            elif kind == ".xls":
                raise TallyError(f"'{name}' is in the old Excel format. "
                                 "Open it in Excel, save it as .xlsx and add that.")
            else:
                raise TallyError(f"'{name}' isn't a file Tally can read. Use Excel (.xlsx) or CSV files.")
    done: dict[str, dict] = {}
    for s in sheets:
        _clean(con, s, options, out, done)
    if not out.tables:
        con.close()
        raise TallyError("These files have no rows Tally could read. Each needs a row of column names with data below it.")
    con.execute("CHECKPOINT")
    return con, out


# -- reading ---------------------------------------------------------------------------------------
def _text(con, name: str, data: bytes, at: int, tmp: str) -> list[Sheet]:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")  # what Excel on Windows writes
    if not text.strip():
        return []
    head = text[:20000].splitlines()
    first = re.match(r"sep=(.)\s*$", head[0]) if head else None  # Excel's own hint line
    if first:
        text = text.split("\n", 1)[1] if "\n" in text else ""
        delimiter = first[1]
    else:
        # The separator that gives most lines the same number of columns, and more than one of them.
        def score(d):
            sizes = Counter(len(r) for r in csv.reader(io.StringIO("\n".join(head[:60])), delimiter=d) if any(r))
            size, n = max(sizes.items(), key=lambda x: (x[0] > 1, x[1] * min(x[0], 6)), default=(1, 0))
            return (size > 1, n * min(size, 6))
        delimiter = max(",;\t|", key=score)
    path = Path(tmp) / f"{at}.csv"
    path.write_text(text, encoding="utf8", newline="")
    raw = f"_raw{at}"
    try:
        con.execute(f"CREATE TABLE {raw} AS SELECT * FROM read_csv({_s(path.as_posix())}, all_varchar=true, header=false, "
                    f"delim={_s(delimiter)}, quote='\"', escape='\"', null_padding=true, strict_mode=false, "
                    "max_line_size=20000000, parallel=false)")
    except duckdb.Error:
        raise TallyError(f"'{name}' couldn't be read as a table. Open it in Excel, save it as .xlsx and add that.") from None
    cols = [r[0] for r in con.execute(f"DESCRIBE {raw}").fetchall()]
    named = ", ".join(f"{_q(c)} AS c{i}" for i, c in enumerate(cols))
    con.execute(f"CREATE OR REPLACE TABLE {raw} AS SELECT {named}, row_number() OVER () AS _row FROM {raw}")
    return [Sheet(name, table_name(Path(name).stem), raw, len(cols), delimiter == ";")]


def _workbook(con, name: str, data: bytes, at: int, out: Loaded) -> list[Sheet]:
    import openpyxl
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            unpacked = sum(i.file_size for i in z.infolist())
    except zipfile.BadZipFile:
        unpacked = 0  # openpyxl says what is wrong with it
    if unpacked > MAX_UNPACKED:
        raise TallyError(f"'{name}' is too large to open safely. Save the sheet you need as CSV and add that.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            book = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception:  # openpyxl raises many kinds for a damaged or protected file
        raise TallyError(f"'{name}' couldn't be opened. If it has a password, save a copy without one.") from None

    def cell(v):
        if v is None:
            return None
        if isinstance(v, bool):
            return "yes" if v else "no"
        if isinstance(v, (int, float)):
            return NATIVE_NUMBER + repr(v)
        if isinstance(v, datetime):
            return NATIVE_DATE + v.isoformat(sep=" ", timespec="seconds")
        if isinstance(v, date):
            return NATIVE_DATE + v.isoformat() + " 00:00:00"
        return v.isoformat(timespec="minutes") if isinstance(v, time) else str(v)
    found = []
    for ws in book.worksheets:
        if ws.sheet_state != "visible":
            out.notes.append(dict(kind="skipped", table="", text=f"The hidden sheet '{ws.title}' in {name} was left out."))
            continue
        ws.reset_dimensions()  # one stray cell far away would otherwise make every row thousands of cells wide
        rows, used = [], set()
        for at_row, r in enumerate(ws.iter_rows(values_only=True), 1):
            cells = {i: cell(v) for i, v in enumerate(r) if v is not None and v != ""}
            if cells:
                rows.append((at_row, cells))
                used |= cells.keys()
        if not rows:
            continue
        # Empty columns are dropped here. A header, even a lone one, is a filled cell.
        used = sorted(used)
        if len(used) > 400:
            raise TallyError(f"The sheet '{ws.title}' in {name} has {len(used)} columns. Tally reads lists with up to 400.")
        width = len(used)
        raw = f"_raw{at + len(found)}"
        con.execute(f"CREATE TABLE {raw} ({', '.join(f'c{i} VARCHAR' for i in range(width))}, _row BIGINT)")
        filled = [[*(cells.get(i) for i in used), at_row] for at_row, cells in rows]
        for i in range(0, len(filled), 500):
            part = filled[i:i + 500]
            one = "(" + ", ".join("?" * (width + 1)) + ")"
            con.execute(f"INSERT INTO {raw} VALUES {', '.join([one] * len(part))}", [v for r in part for v in r])
        found.append((ws.title, raw, width))
    book.close()
    stem = Path(name).stem
    plain = [t for t, *_ in found if not re.fullmatch(r"(sheet|feuil|tabelle|hoja|foglio|blad) ?\d*", t.casefold())]
    def called(t):
        if t not in plain or len(found) == 1:
            return stem
        return stem if _noise(t) else t  # sheets called "January" and "February" are one list
    return [Sheet(f"{name}, sheet '{t}'" if len(found) > 1 else name, table_name(called(t)), raw, width) for t, raw, width in found]


# -- cleaning --------------------------------------------------------------------------------------
def _clean(con, s: Sheet, options: Options, out: Loaded, done: dict[str, dict]) -> None:
    def note(kind, text):
        out.notes.append(dict(kind=kind, table=s.table, text=text))

    cols = [f"c{i}" for i in range(s.width)]
    empty = ", ".join(_s(x) for x in EMPTY)
    con.execute(f"UPDATE {s.raw} SET " + ", ".join(
        f"{c} = CASE WHEN lower(trim({c})) IN ({empty}) THEN NULL ELSE trim({c}) END" for c in cols))
    filled = " + ".join(f"({c} IS NOT NULL)::INT" for c in cols)
    con.execute(f"DELETE FROM {s.raw} WHERE {filled} = 0")
    top = con.execute(f"SELECT {', '.join(cols)}, _row FROM {s.raw} ORDER BY _row LIMIT 30").fetchall()
    header = _header([r[:-1] for r in top])
    if header is None:
        con.execute(f"DROP TABLE {s.raw}")
        note("skipped", f"{s.source} was left out, because it has no row of column names with data below it.")
        return
    if header:
        note("title", f"{s.source}: the {f'first {header} lines' if header > 1 else 'line'} above the column names "
                      f"{'were' if header > 1 else 'was'} skipped.")
    s.title = " ".join(str(v) for x in top[:header] for v in x[:-1] if v)
    names, titles = _names(top[header][:-1]), top[header][:-1]
    con.execute(f"DELETE FROM {s.raw} WHERE _row <= {top[header][-1]}")
    same = " AND ".join(f"{c} IS NOT DISTINCT FROM {_s(v) if v is not None else 'NULL'}" for c, v in zip(cols, titles))
    con.execute(f"DELETE FROM {s.raw} WHERE {same}")  # exports repeat the header on every printed page
    have = con.execute(f"SELECT {', '.join(f'COUNT({c})' for c in cols)} FROM {s.raw}").fetchone()
    kept = [(c, n) for c, n, k in zip(cols, names, have) if k]
    if not kept:
        con.execute(f"DROP TABLE {s.raw}")
        note("skipped", f"{s.source} was left out, because there is no data below its column names.")
        return
    kept = _headings(con, s, kept, titles, note)
    _totals(con, s, [c for c, _ in kept], note)
    _sections(con, s, kept, note)
    typical = _types(con, s, kept, options, out, note)
    typical = _full_names(typical)
    select = f"SELECT {', '.join(f'{e} AS {_q(n)}' for n, e in typical)} FROM {s.raw} ORDER BY _row"
    con.execute(f"CREATE TABLE _new AS {select}")
    con.execute(f"DROP TABLE {s.raw}")
    if not _unpivot(con, s, note):
        _last_sum(con, s, note)
        _carry_down(con, s, note)
        _baskets(con, s, note)
    twice = con.execute("SELECT COUNT(*) - (SELECT COUNT(*) FROM (SELECT DISTINCT * FROM _new)) FROM _new").fetchone()[0]
    if twice:
        note("repeats", f"{s.source}: {twice:,} row{'s are' if twice > 1 else ' is'} exactly like another one, and counted as well. "
                        "In a list of sales that is usually the same thing sold twice.")
    _place(con, s, out, done, note)


def _full_names(typed: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """'Billing First Name' and 'Billing Last Name' are one person, and reports need one name."""
    have = dict(typed)
    for first in [n for n in have if n.endswith(("first_name", "firstname"))]:
        start = re.sub("first_?name$", "", first)
        last = next((n for n in (start + "last_name", start + "lastname", start + "surname") if n in have), None)
        full = f"{start or 'customer_'}name"
        if last and full not in have:
            typed = [*typed, (full, f"nullif(trim(concat_ws(' ', {have[first]}, {have[last]})), '')")]
    return typed


MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def _month(name: str) -> tuple[int | None, int] | None:
    """'jan_26', 'january', 'n_2026_01': (year or None, month)."""
    if h := re.fullmatch(r"n_(20\d\d)_(0?[1-9]|1[0-2])(_0?1)?(_00)*", name):
        return int(h[1]), int(h[2])
    if h := re.fullmatch(rf"(?:n_)?(?:(20\d\d)_)?({'|'.join(MONTHS)})[a-z]{{0,6}}(?:_(20)?(\d\d))?", name):
        year = h[1] or (f"20{h[4]}" if h[4] else None)
        return int(year) if year else None, MONTHS.index(h[2]) + 1
    return None


def _unpivot(con, s: Sheet, note) -> bool:
    """A sheet with a column per month becomes a list with a line per month, which is what every report needs."""
    kinds = _kinds(con, "_new")
    at = {c: m for c, k in kinds.items() if k == "number" and (m := _month(c))}
    labels = [c for c, k in kinds.items() if k not in ("number", "DATE")]
    if len(at) < 3 or not labels or len(set(at.values())) < len(at) or len({y is None for y, _ in at.values()}) > 1:
        return False
    said = re.findall(r"20\d\d", f"{s.title} {s.source}")
    year = int(said[0]) if said else date.today().year
    guessed = next(iter(at.values()))[0] is None and not said
    about = set(tidy(f"{s.title} {s.source}").split("_"))
    what = ("quantity" if about & {"units", "quantity", "qty", "volume"} else
            next((w for w in ("expenses", "expense", "costs", "cost", "hours", "budget", "target", "visitors", "stock") if w in about), "sales"))
    names = {c: ("item" if re.fullmatch(r"column_\d+", c) and "item" not in kinds else c) for c in labels}
    totals = " OR ".join(f"coalesce(regexp_full_match(lower({_q(c)}), {_s(TOTAL)}), false)" for c in labels)
    blank = " AND ".join(f"{_q(c)} IS NULL" for c in labels)
    n = con.execute(f"SELECT COUNT(*) FROM _new WHERE {totals} OR {blank}").fetchone()[0]
    keep = ", ".join(f"{_q(c)} AS {_q(names[c])}" for c in labels)
    con.execute("CREATE TABLE _long AS " + " UNION ALL ".join(
        f"SELECT {keep}, DATE '{y or year}-{m:02d}-01' AS date, CAST({_q(c)} AS DECIMAL(18,4)) AS {what} FROM _new "
        f"WHERE {_q(c)} IS NOT NULL AND NOT ({totals} OR {blank})" for c, (y, m) in at.items()))
    con.execute("DROP TABLE _new")
    con.execute("ALTER TABLE _long RENAME TO _new")
    s.pivot = [*names.values(), "date"]
    if what == "sales" and "sales" not in s.table.split("_"):
        s.table += "_sales"
    note("pivot", f"{s.source} has a column for each month, so it was turned into a list with one line per month. The figures are read as {what}"
                  + (f", in {year}, because the file doesn't say which year" if guessed else "")
                  + (f". {n} total line{'s were' if n > 1 else ' was'} left out." if n else "."))
    return True


def _kinds(con, table: str) -> dict[str, str]:
    return {d[0]: _family(d[1]) for d in con.execute(f"SELECT * FROM {_q(table)} LIMIT 0").description}


def _related(a: str, b: str) -> bool:
    """'sales' and 'sales_2', or 'sales_north' and 'sales_south', but not 'sales' and 'sales_returns'."""
    one, two = (re.sub(r"_?\d+$", "", x).split("_") for x in (a, b))
    return one == two or one[0] == two[0] and not (set(one) ^ set(two)) & APART


def _place(con, s: Sheet, out: Loaded, done: dict[str, dict], note) -> None:
    """Adds the new rows to a table of the same kind, or keeps them as one of their own. Either way it says so."""
    kinds = _kinds(con, "_new")
    for t, other in done.items():
        common = kinds.keys() & other.keys()
        alike = len(common) >= 2 and len(common) >= 0.7 * max(len(kinds), len(other)) and all(kinds[c] == other[c] for c in common)
        if alike and _related(t, s.table):
            break
        if alike and kinds == other:
            note("apart", f"{s.source} has the same columns as '{t}' but isn't called the same, so it is kept apart and is not part of "
                          f"the sales reports of '{t}'." + (" Returns are not taken off either." if set(s.table.split("_")) & APART else ""))
        elif not alike and _related(t, s.table) and len(common) >= 2:
            note("apart", f"{s.source} looks like more of '{t}', but its columns are different, so it is kept apart and is not part of "
                          "the same reports. Use the same export settings for both files.")
    else:
        name, n = s.table, 2
        while name in done:
            name, n = f"{s.table}_{n}", n + 1
        con.execute(f"ALTER TABLE _new RENAME TO {_q(name)}")
        done[name] = kinds
        out.tables.append(name)
        return
    fresh = _overlap(con, s, t, sorted(common), other, note)
    # Rebuilt rather than inserted into: a file of whole amounts must not round the cents of the next one.
    con.execute(f"CREATE TABLE _both AS SELECT * FROM {_q(t)} UNION ALL BY NAME SELECT * FROM _new")
    con.execute(f"DROP TABLE {_q(t)}")
    con.execute("DROP TABLE _new")
    con.execute(f"ALTER TABLE _both RENAME TO {_q(t)}")
    done[t] = _kinds(con, t)
    if fresh:
        note("joined", f"{s.source}: {fresh:,} row{'s' if fresh > 1 else ''} added to '{t}', which has the same columns.")


KEY = (r"(.*_)?(no|nr|num|number|id|ref|reference|code)|n_ticket|name|(.*_)?(order|receipt|ticket|rechnungsnummer)"
       r"|invoice|transaction|sale|bill|facture|factura")


NOT_KEY = {"discount", "coupon", "promo", "voucher", "postcode", "postal", "zip", "country", "currency", "tax", "vat",
           "phone", "account", "state", "area"}


def _listed(table: str, keys: list[str]) -> str:
    return (f"SELECT DISTINCT {', '.join(map(_q, keys))} FROM {_q(table)} WHERE " + " AND ".join(f"{_q(k)} IS NOT NULL" for k in keys))


def _sets(table: str, keys: list[str], rest: list[str], kinds: dict, where: str) -> str:
    """One line per order, with everything its lines say in each column."""
    ks = ", ".join(map(_q, keys))
    v = [f"CAST(CAST({_q(c)} AS DOUBLE) AS VARCHAR)" if kinds[c] == "number" else f"CAST({_q(c)} AS VARCHAR)" for c in rest]
    return (f"SELECT {ks}, row_number() OVER (ORDER BY {ks}) AS _i, "
            + ", ".join(f"string_agg({x}, '|' ORDER BY {x}) AS v{i}" for i, x in enumerate(v)) + f" FROM {_q(table)} WHERE {where} GROUP BY {ks}")


def _newer(con, s: Sheet, t: str, common: list[str], kinds: dict, note) -> int | None:
    """Orders that are in both files count once, as the newer file has them. None when no number tells the orders apart."""
    days = [c for c in common if kinds[c] == "DATE"]
    day = max(days, key=lambda c: con.execute(f"SELECT COUNT({_q(c)}) FROM {_q(t)}").fetchone()[0]) if days else None
    # A coupon or a postcode is a code as well, but not one that tells two orders apart. Neither is a column most lines leave empty.
    share = ", ".join(f"COUNT({_q(c)}) >= 0.8 * COUNT(*)" for c in common)
    filled = con.execute(f"SELECT {share} FROM _new").fetchone()
    likely = sorted((c for c, full in zip(common, filled, strict=True) if full and
                     kinds[c] != "DATE" and re.fullmatch(KEY, c) and not NOT_KEY & set(c.split("_"))),
                    key=lambda c: not re.search("order|receipt|invoice|transaction|ticket|sale|rechnung", c))
    for keys in ([s.pivot] if s.pivot else [[c] for c in likely]):
        if not s.pivot and day:
            # Receipt numbers that begin again each day only mean something together with the day.
            many, n = con.execute(f"SELECT COUNT(*) FILTER (WHERE d > 1), COUNT(*) FROM (SELECT COUNT(DISTINCT {_q(day)}) AS d FROM {_q(t)} "
                                  f"WHERE {_q(keys[0])} IS NOT NULL GROUP BY {_q(keys[0])})").fetchone()
            if many > 0.05 * n:
                keys = [keys[0], day]
        shared = con.execute(f"SELECT COUNT(*) FROM ({_listed(t, keys)} INTERSECT {_listed('_new', keys)})").fetchone()[0]
        if not shared:
            continue
        ks = ", ".join(map(_q, keys))
        both = f"({ks}) IN ({_listed(t, keys)} INTERSECT {_listed('_new', keys)})"
        changed = shared
        rest = [c for c in common if c not in keys][:25]
        if rest:
            # Two tills can both have a receipt 12. The same order looks the same in both files, far more than two different orders do.
            same = [f"(a.v{i} IS NOT DISTINCT FROM b.v{i})::INT" for i in range(len(rest))]
            con.execute(f"CREATE OR REPLACE TEMP TABLE _a AS {_sets(t, keys, rest, kinds, both)}")
            con.execute(f"CREATE OR REPLACE TEMP TABLE _b AS {_sets('_new', keys, rest, kinds, both)}")
            points = f"({' + '.join(same)}) / {len(rest)}.0"
            alike, changed = con.execute(f"SELECT avg({points}), COUNT(*) FILTER (WHERE {points} < 1) FROM _a a JOIN _b b USING (_i)").fetchone()
            chance = con.execute(f"SELECT avg({points}) FROM _a a JOIN _b b ON b._i = a._i + 1").fetchone()[0] or 0
            con.execute("DROP TABLE _a")
            con.execute("DROP TABLE _b")
            if not s.pivot and (alike < 0.6 or alike - chance < 0.5 * (1 - chance)):
                continue
        size, old = con.execute(f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {both}) FROM _new").fetchone()
        con.execute(f"CREATE OR REPLACE TEMP TABLE _drop AS {_listed('_new', keys)}")
        con.execute(f"DELETE FROM {_q(t)} WHERE ({ks}) IN (SELECT {ks} FROM _drop)")
        con.execute("DROP TABLE _drop")
        name = "month and line" if s.pivot else f"'{keys[0]}'"
        note("overlap", f"{s.source}: {old:,} of its rows were already here with the same {name}, so they count once. "
                        + (f"{changed:,} had changed, and the version in this file is used." if changed else "Nothing in them had changed."))
        return size - old
    return None


def _overlap(con, s: Sheet, t: str, common: list[str], kinds: dict, note) -> int:
    """Exports are often made again for a longer period. The same sale must not count twice."""
    if (fresh := _newer(con, s, t, common, kinds, note)) is not None:
        return fresh
    size = con.execute("SELECT COUNT(*) FROM _new").fetchone()[0]
    cols = ", ".join(f"CAST({_q(c)} AS DOUBLE) AS {_q(c)}" if kinds[c] == "number" else _q(c) for c in common)
    numbered = f"SELECT *, row_number() OVER (PARTITION BY {', '.join(_q(c) for c in common)}) AS _n FROM"
    con.execute(f"CREATE TEMP TABLE _old AS {numbered} (SELECT {cols} FROM {_q(t)})")
    con.execute("CREATE TEMP TABLE _num AS SELECT rowid AS _at, row_number() OVER (PARTITION BY "
                f"{', '.join(_q(c) for c in common)}) AS _n, {cols} FROM _new")
    match = " AND ".join(f"o.{_q(c)} IS NOT DISTINCT FROM n.{_q(c)}" for c in [*common, "_n"])
    con.execute(f"CREATE TEMP TABLE _same AS SELECT n._at FROM _num n SEMI JOIN _old o ON {match}")
    both = con.execute("SELECT COUNT(*) FROM _same").fetchone()[0]
    day = next((c for c in common if kinds[c] == "DATE"), None)
    shared = con.execute(f"SELECT COUNT(*) FROM _num WHERE {_q(day)} BETWEEN (SELECT min({_q(day)}) FROM _old) AND "
                         f"(SELECT max({_q(day)}) FROM _old)").fetchone()[0] if day else size
    if both and both >= 0.5 * max(1, shared):
        con.execute("DELETE FROM _new WHERE rowid IN (SELECT _at FROM _same)")
        note("overlap", f"{s.source}: {both:,} of its {size:,} rows were already in '{t}' and are left out, so nothing is counted twice.")
        size -= both
    elif both:
        note("alike", f"{s.source}: {both:,} row{'s are' if both > 1 else ' is'} identical to rows already in '{t}'. "
                      "They are counted as separate sales.")
    for x in ("_old", "_num", "_same"):
        con.execute(f"DROP TABLE {x}")
    return size


def _family(kind) -> str:
    kind = str(kind).upper()
    return "number" if re.match(r"(BIG|HUGE)?INT|DECIMAL|DOUBLE", kind) else kind


def _header(rows: list[tuple]) -> int | None:
    """The first row that is as wide as the data below it and made of words."""
    if len(rows) < 2:
        return None
    width = sorted(sum(v is not None for v in r) for r in rows)[len(rows) // 2]
    for i, r in enumerate(rows[:-1]):
        cells = [v for v in r if v is not None]
        wordy = [v for v in cells if v[0] not in (NATIVE_NUMBER, NATIVE_DATE) and re.search(r"[^\W\d_]", v)]
        if len(cells) >= max(1, width * 0.6) and len(wordy) >= len(cells) * 0.8 and len(set(cells)) >= len(cells) * 0.5:
            return i
    return None


def _names(cells) -> list[str]:
    out: list[str] = []
    for i, v in enumerate(cells):
        name = tidy(v.lstrip(NATIVE_NUMBER + NATIVE_DATE)) if v else ""
        name = name or f"column_{i + 1}"
        if name[0].isdigit():
            name = f"n_{name}"
        base, n = name, 2
        while name in out:
            name, n = f"{base}_{n}", n + 1
        out.append(name)
    return out


def _headings(con, s: Sheet, kept, titles, note):
    """Reports such as QuickBooks' put the customer on a line of its own, above that customer's sales."""
    if len(kept) < 4:
        return kept
    c = kept[0][0]
    rest = " + ".join(f"({x} IS NOT NULL)::INT" for x, _ in kept[1:])
    lone, bare, n = con.execute(f"SELECT COUNT(*) FILTER (WHERE {c} IS NOT NULL AND {rest} = 0), COUNT(*) FILTER (WHERE {c} IS NULL), "
                                f"COUNT(*) FROM {s.raw}").fetchone()
    if not lone or bare < 0.5 * n or lone + bare < 0.7 * n:
        return kept
    con.execute(f"DELETE FROM {s.raw} WHERE regexp_full_match(lower({c}), {_s(GROUP_TOTAL)}) OR regexp_full_match(lower({c}), {_s(TOTAL)})")
    con.execute(f"CREATE OR REPLACE TABLE {s.raw} AS SELECT * REPLACE (last_value({c} IGNORE NULLS) OVER (ORDER BY _row) AS {c}), "
                f"({c} IS NOT NULL AND {rest} = 0) AS _alone FROM {s.raw}")
    con.execute(f"DELETE FROM {s.raw} WHERE _alone")
    name = kept[0][1]
    if not titles[int(c[1:])]:
        about = tidy(s.source)
        name = next((w for w in ("customer", "product", "item", "supplier", "employee") if w in about), "heading")
        name = {"item": "product"}.get(name, name)
        name = name if name not in {x for _, x in kept[1:]} else f"{name}_group"
    note("headings", f"{s.source}: the heading lines were copied next to their rows as '{name}', and the totals under them left out.")
    return [(c, name), *kept[1:]]


def _sections(con, s: Sheet, kept, note) -> None:
    """'JANUARY' on a line of its own, above that month's rows, says nothing the rows don't."""
    if len(kept) < 4:
        return
    rest = " + ".join(f"({x} IS NOT NULL)::INT" for x, _ in kept[1:])
    lone, n = con.execute(f"SELECT COUNT(*) FILTER (WHERE {rest} = 0), COUNT(*) FROM {s.raw}").fetchone()
    if 0 < lone < 0.4 * n:
        con.execute(f"DELETE FROM {s.raw} WHERE {rest} = 0")
        many = lone > 1
        note("headings", f"{s.source}: {lone} line{'s' if many else ''} with only a heading in '{kept[0][1]}' {'were' if many else 'was'} left out.")


BASKET = r"\d{1,4} ?[xX×] ?\S.*"


def _baskets(con, s: Sheet, note) -> None:
    """Card readers write a whole sale in one cell: '1 x Brownie, 2 x Wrap'. Each product gets a line; the amounts stay on the first."""
    kinds = _kinds(con, "_new")
    if any(c in kinds for c in ("quantity", "qty")):
        return
    count = r"\d{1,4} ?[xX×] ?"
    for c in (c for c, k in kinds.items() if k not in ("number", "DATE")):
        n, fits, several = con.execute(
            f"SELECT COUNT({_q(c)}), COUNT(*) FILTER (WHERE regexp_full_match({_q(c)}, {_s(BASKET)})), "
            f"COUNT(*) FILTER (WHERE regexp_matches({_q(c)}, {_s(', ?' + count)})) FROM _new").fetchone()
        if not n or fits < 0.8 * n or not several:
            continue
        shown = [] if any(re.fullmatch(KEY, x) for x in kinds) else ["_at AS sale_number"]
        for x, k in kinds.items():
            if x == c:
                shown.append(f"trim(regexp_replace(_one, {_s('^' + count)}, '')) AS {_q(x)}")
                shown.append(f"coalesce(try_cast(regexp_extract(_one, {_s('^([0-9]{1,4}) ?[xX×]')}, 1) AS INTEGER), 1) AS quantity")
            else:  # amounts belong to the sale, so they are written once
                shown.append(f"CASE WHEN _i = 1 THEN {_q(x)} END AS {_q(x)}" if k == "number" else _q(x))
        parts = f"string_split(regexp_replace(coalesce({_q(c)}, ''), {_s(', ?(' + count + ')')}, chr(30) || '\\1', 'g'), chr(30))"
        con.execute(f"CREATE TABLE _long AS SELECT {', '.join(shown)} FROM (SELECT *, unnest(_all) AS _one, generate_subscripts(_all, 1) AS _i "
                    f"FROM (SELECT *, rowid AS _at, {parts} AS _all FROM _new)) ORDER BY _at, _i")
        con.execute(f"UPDATE _long SET {_q(c)} = NULL, quantity = NULL WHERE {_q(c)} = ''")
        con.execute("DROP TABLE _new")
        con.execute("ALTER TABLE _long RENAME TO _new")
        note("baskets", f"{s.source}: '{c}' lists several products in one cell, so each got a line of its own. "
                        "The amounts are counted once per sale.")
        return


def _totals(con, s: Sheet, cols: list[str], note) -> None:
    """A total line would double every sum. It has fewer cells than usual, or its label stands where a date or number belongs."""
    filled = " + ".join(f"({c} IS NOT NULL)::INT" for c in cols)
    mostly = [f"COUNT(*) FILTER (WHERE regexp_matches({c}, '[0-9]')) >= 0.8 * COUNT({c})" for c in cols]
    figures = con.execute(f"SELECT {', '.join(mostly)} FROM {s.raw}").fetchone()
    says = {c: f"coalesce(regexp_full_match(lower({c}), {_s(TOTAL)}), false)" for c in cols}
    usual = con.execute(f"SELECT median({filled}) FROM {s.raw}").fetchone()[0] or 0
    odd = " OR ".join(says[c] for c, f in zip(cols, figures) if f) or "false"
    where = f"(({' OR '.join(says.values())}) AND {filled} < {usual}) OR {odd}"
    n = con.execute(f"SELECT COUNT(*) FROM {s.raw} WHERE {where}").fetchone()[0]
    if n:
        con.execute(f"DELETE FROM {s.raw} WHERE {where}")
        note("total", f"{s.source}: {n} total line{'s' if n > 1 else ''} left out, so nothing is counted twice.")


def _last_sum(con, s: Sheet, note) -> None:
    """A total at the bottom without the word 'total': a nearly empty line that is exactly the sum of all above it."""
    kinds = _kinds(con, "_new")
    numbers = [c for c, k in kinds.items() if k == "number"]
    n = con.execute("SELECT COUNT(*) FROM _new").fetchone()[0]
    if not numbers or n < 4 or len(kinds) < 3:
        return
    last = con.execute(f"SELECT {', '.join(_q(c) for c in kinds)} FROM _new WHERE rowid = (SELECT max(rowid) FROM _new)").fetchone()
    have = {c: v for c, v in zip(kinds, last) if v is not None}
    if not have or not have.keys() <= set(numbers) or len(have) > 0.6 * len(kinds):
        return
    sums = con.execute(f"SELECT {', '.join(f'SUM({_q(c)})' for c in have)} FROM _new WHERE rowid < (SELECT max(rowid) FROM _new)").fetchone()
    if any(v and x is not None and abs(float(v) - float(x)) < 0.011 for v, x in zip(have.values(), sums)):
        con.execute("DELETE FROM _new WHERE rowid = (SELECT max(rowid) FROM _new)")
        note("total", f"{s.source}: the last line adds up the ones above it, so it was left out and nothing is counted twice.")


def _carry_down(con, s: Sheet, note) -> None:
    """Shop exports write the customer, status and date only on the first line of an order with several products."""
    kinds = _kinds(con, "_new")
    for key in [c for i, c in enumerate(kinds) if i < 3 or re.fullmatch(KEY, c)][:8]:
        # Lines after the first, in orders of which every line follows the one before.
        con.execute(f"CREATE OR REPLACE TEMP TABLE _at AS SELECT rowid AS _at, {_q(key)} AS _k, "
                    f"row_number() OVER (PARTITION BY {_q(key)} ORDER BY rowid) AS _n FROM _new WHERE {_q(key)} IS NOT NULL")
        later, spread = con.execute("SELECT COUNT(*) FILTER (WHERE _n > 1), (SELECT COUNT(*) FROM (SELECT 1 FROM _at GROUP BY _k "
                                    "HAVING max(_at) - min(_at) >= COUNT(*))) FROM _at").fetchone()
        if later < 2 or spread:
            continue
        rest = [c for c in kinds if c != key and kinds[c] != "number"]
        if not rest:
            break
        got = con.execute(f"SELECT {', '.join(f'COUNT({_q(c)}) FILTER (WHERE _n > 1), COUNT({_q(c)}) FILTER (WHERE _n = 1)' for c in rest)} "
                          "FROM _new JOIN _at ON _new.rowid = _at._at").fetchone()
        once = [c for i, c in enumerate(rest) if got[2 * i] == 0 and got[2 * i + 1]]
        if len(once) < 2:
            continue
        sets = ", ".join(f"{_q(c)} = f.{_q(c)}" for c in once)
        con.execute(f"UPDATE _new SET {sets} FROM (SELECT _k, {', '.join(_q(c) for c in once)} FROM _new JOIN _at ON _new.rowid = _at._at "
                    f"WHERE _n = 1) f WHERE _new.{_q(key)} = f._k")
        shown = ", ".join(f"'{c}'" for c in once[:3]) + (f" and {len(once) - 3} more" if len(once) > 3 else "")
        note("carried", f"{s.source}: {shown} stand only on the first line of each '{key}', so they were copied to its other lines.")
        break
    con.execute("DROP TABLE IF EXISTS _at")


MONEY = r"[\s\x{00A0}\x{202F}''$€£¥₹₺₽]|(?i:usd|eur|gbp|chf|cad|aud|mad|dzd|tnd|aed|sar|egp|try|inr|zł|kr\.?)"
POINT = r"[+-]?(\d+|\d{1,3}(,\d{3})+)(\.\d+)?"
COMMA = r"[+-]?(\d+|\d{1,3}(\.\d{3})+)(,\d+)?"
DAY_MONTH = ("%d/%m/%Y", "%d/%m/%y")
MONTH_DAY = ("%m/%d/%Y", "%m/%d/%y")
CLEAR = ("%Y/%m/%d", "%Y%m%d", "%d/%b/%Y", "%d/%b/%y", "%d/%B/%Y", "%b/%d/%Y", "%B/%d/%Y")


def _types(con, s: Sheet, cols, options: Options, out: Loaded, note) -> list[tuple[str, str]]:
    """Decides what each column holds. Returns (name, SQL expression) pairs."""
    def count(*conditions):
        return con.execute(f"SELECT {', '.join(f'COUNT(*) FILTER (WHERE {x})' for x in conditions)} FROM {s.raw}").fetchone()

    def fits(core, pattern):
        return f"regexp_full_match({core}, '{pattern}')"

    prepared, votes = {}, Counter()
    for c, _ in cols:
        n, native_n, native_d, zeros, percent = count(
            f"{c} IS NOT NULL", f"{c}[1] = chr(1)", f"{c}[1] = chr(2)", f"regexp_full_match({c}, '0\\d+')",
            f"ends_with({c}, '%')")
        bare = f"regexp_replace({c}, '{MONEY}|%', '', 'g')"
        bare = (f"CASE WHEN regexp_full_match({bare}, '\\(.*\\)|.*\\d-') THEN '-' || regexp_replace({bare}, '[()-]', '', 'g') "
                f"ELSE {bare} END")
        text = f"({c}[1] NOT IN (chr(1), chr(2)))"
        point, comma, only_point, only_comma = count(
            f"{text} AND {fits(bare, POINT)}", f"{text} AND {fits(bare, COMMA)}",
            f"{text} AND {fits(bare, POINT)} AND NOT {fits(bare, COMMA)}",
            f"{text} AND {fits(bare, COMMA)} AND NOT {fits(bare, POINT)}")
        votes["point"] += only_point
        votes["comma"] += only_comma
        prepared[c] = (n, native_n, native_d, zeros, percent, bare, point, comma, only_point, only_comma)

    dates = {}
    day_votes = Counter()
    for c, _ in cols:
        n, native_n, *_ = prepared[c]
        # "03.04.2025 14:05" and "3-4-25": one separator, and the time set aside.
        day = f"regexp_replace(regexp_replace({c}, '[T ]+\\d{{1,2}}:\\d\\d.*$', ''), '[-. ,]+', '/', 'g')"
        looks = count(f"regexp_matches({c}, '^\\w{{1,9}}[-/. ,]+\\w{{1,9}}[-/. ,]+\\d{{2,4}}')"
                      f" OR regexp_full_match({c}, '(19|20)\\d{{6}}')")[0]
        if not looks or native_n:
            continue
        # The same days come back on thousands of rows, so each different one is read once.
        con.execute(f"ALTER TABLE {s.raw} ADD COLUMN {c}_text VARCHAR")
        con.execute(f"UPDATE {s.raw} SET {c}_text = {day} WHERE {c}[1] NOT IN (chr(1), chr(2))")
        ways = (("day", DAY_MONTH), ("month", MONTH_DAY), ("clear", CLEAR))
        sums = con.execute("SELECT " + ", ".join(f"COALESCE(SUM(n) FILTER (WHERE {_parse('t', f)} IS NOT NULL), 0)" for _, f in ways)
                           + f" FROM (SELECT {c}_text AS t, COUNT(*) AS n FROM {s.raw} GROUP BY 1)").fetchone()
        tried = {k: int(v) for (k, _), v in zip(ways, sums)}
        dates[c] = (day, tried)
        if tried["day"] != tried["month"]:
            day_votes["day" if tried["day"] > tried["month"] else "month"] += 1

    typed = []
    for c, name in cols:
        n, native_n, native_d, zeros, percent, bare, point, comma, only_point, only_comma = prepared[c]
        words = set(name.split("_"))
        native_day = f"TRY_CAST(substr({c}, 2) AS TIMESTAMP)"
        plain = (f"CASE WHEN {c}[1] = chr(1) THEN regexp_replace(substr({c}, 2), '\\.0$', '') "
                 f"WHEN {c}[1] = chr(2) THEN substr({c}, 2, 10) ELSE {c} END")

        if native_d or c in dates:
            day, tried = dates.get(c, (None, dict(day=0, month=0, clear=0)))
            order = "day" if tried["day"] >= tried["month"] else "month"
            if tried["day"] and tried["day"] == tried["month"]:
                order = ("day" if options.day_first else "month") if options.day_first is not None else (
                    "month" if day_votes["month"] > day_votes["day"] else "day")
                if day_votes["month"] == day_votes["day"] or options.day_first is not None:
                    why = ""
                    if options.day_first is None and (better := _in_order(con, s, c)):
                        order, why = better, ", because that way the lines are in order"
                    out.ambiguous_dates = True
                    note("dates", f"{s.source}: '{name}' could be day first or month first. Tally reads it "
                                  f"{'day' if order == 'day' else 'month'} first{why}. You can change that under Your data.")
            formats = (*CLEAR, *(DAY_MONTH if order == "day" else MONTH_DAY))
            if day:
                con.execute(f"ALTER TABLE {s.raw} ADD COLUMN {c}_day TIMESTAMP")
                con.execute(f"UPDATE {s.raw} SET {c}_day = d.day FROM (SELECT t, {_parse('t', formats)} AS day FROM "
                            f"(SELECT DISTINCT {c}_text AS t FROM {s.raw})) d WHERE {c}_text = d.t")
            read = f"CASE WHEN {c}[1] = chr(2) THEN {native_day}{f' ELSE {c}_day' if day else ''} END"
            good = count(f"{read} IS NOT NULL")[0]
            if good >= n * SHARE:
                _report(con, s, c, name, read, n - good, "a date", note)
                typed.append((name, f"CAST({read} AS DATE)"))
                hour = (f"CASE WHEN {c}[1] = chr(2) THEN substr({c}, 13, 5) "
                        f"ELSE regexp_extract({c}, '[T ](\\d{{1,2}}:\\d\\d)', 1) END")
                late = (f"CASE WHEN regexp_matches({c}, '[Pp]\\.?[Mm]\\.?$') THEN 12 ELSE 0 END - CASE WHEN regexp_matches({c}, "
                        f"'[ 0-9][AaPp]\\.?[Mm]\\.?$') AND regexp_matches({c}, '[T ]12:') THEN 12 ELSE 0 END")
                hours = con.execute(f"SELECT COUNT(DISTINCT nullif({hour}, '')) FROM {s.raw}").fetchone()[0]
                if hours > 1:
                    clock = f"CAST(split_part(nullif({hour}, ''), ':', 1) AS INT) + {late}"
                    typed.append((f"{name}_hour", f"lpad(CAST({clock} AS VARCHAR), 2, '0') || ':00'"))
                continue

        clock = f"regexp_extract({c}, '^(\\d{{1,2}}):\\d\\d(:\\d\\d)?( ?[AaPp][Mm])?$', 1)"
        if words & {"time", "heure", "hora", "uhrzeit", "hour"} and count(f"{clock} <> ''")[0] >= n * SHARE:
            late = f"(regexp_matches({c}, '[Pp][Mm]$')::INT - regexp_matches({c}, '[AaPp][Mm]$')::INT * ({clock} = '12')::INT) * 12"
            typed += [(name, plain), (f"{name}_hour", f"lpad(CAST(TRY_CAST({clock} AS INT) + {late} AS VARCHAR), 2, '0') || ':00'")]
            continue

        code = zeros or words & CODES
        numeric = native_n + max(point, comma)
        if not code and numeric >= n * SHARE:
            either = max(point, comma) - (only_point if point >= comma else only_comma)
            use_comma = comma > point
            if point == comma and point:
                unclear = count(f"regexp_full_match({bare}, '[+-]?\\d{{1,3}}([.,]\\d{{3}})')")[0]
                use_comma = votes["comma"] > votes["point"] or (votes["comma"] == votes["point"] and s.comma
                                                                 and not count(f"regexp_matches({c}, '[$£]')")[0])
                if unclear and either and votes["comma"] == votes["point"]:
                    out.ambiguous_numbers = True
                    if options.decimal_comma is not None:
                        use_comma = options.decimal_comma
                    dot = count(f"contains({c}, '.')")[0] > 0
                    big = dot == use_comma  # the mark is the one that groups thousands
                    note("numbers", f"{s.source}: '{name}' has values such as 1{'.' if dot else ','}234. Tally reads that as "
                                    f"{'one thousand two hundred and thirty-four' if big else 'a bit over one'}.")
            signs = [x for x, k in zip("$€£", count(*(f"contains({c}, '{x}')" for x in "$€£"))) if k]
            if len(signs) > 1:
                note("currency", f"{s.source}: '{name}' has amounts in {' and '.join(signs)}. They are added up as if they were one currency, "
                                 "so split them over two files or add a currency column.")
            swapped = f"replace(replace({bare}, '.', ''), ',', '.')" if use_comma else f"replace({bare}, ',', '')"
            valid = fits(bare, COMMA if use_comma else POINT)
            digits = f"CASE WHEN {c}[1] = chr(1) THEN substr({c}, 2) WHEN {valid} THEN {swapped} END"
            whole, long = count(f"TRY_CAST({digits} AS DOUBLE) = floor(TRY_CAST({digits} AS DOUBLE))",
                                f"length(regexp_replace({digits}, '\\D', '', 'g')) > 15 AND {c}[1] <> chr(1)")
            if not long:
                kind = "BIGINT" if whole == numeric else "DECIMAL(18,4)"
                read = f"TRY_CAST(TRY_CAST({digits} AS DOUBLE) AS {kind})"
                good = count(f"{read} IS NOT NULL")[0]
                _report(con, s, c, name, read, n - good, "a number", note)
                label = f"{name}_percent" if percent >= n * SHARE and "percent" not in words else name
                typed.append((label, read))
                continue
        typed.append((name, plain))
    return typed


def _in_order(con, s: Sheet, c: str) -> str | None:
    """Exports are sorted, and cover days that follow each other. If only one way of reading the dates gives that, it is the right one."""
    broken, span = {}, {}
    for order, formats in (("day", DAY_MONTH), ("month", MONTH_DAY)):
        days = f"SELECT _row, {_parse(f'{c}_text', formats)} AS d FROM {s.raw} WHERE {c}_text IS NOT NULL"
        n, up, down, ahead, days_, wide = con.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE d < p), COUNT(*) FILTER (WHERE d > p), COUNT(*) FILTER (WHERE d > current_date + 62), "
            "COUNT(DISTINCT d), date_diff('day', min(d), max(d)) "
            f"FROM (SELECT d, lag(d) OVER (ORDER BY _row) AS p FROM ({days}))").fetchone()
        broken[order] = (min(up, down) + ahead) / max(1, n)
        span[order] = wide or 0
    a, b = broken["day"], broken["month"]
    if days_ >= 6 and max(span.values()) >= 5 * max(1, min(span.values())):
        return min(span, key=span.get)  # not the 11th of every month, but every day of November
    return None if min(a, b) > 0.02 or max(a, b) < 0.1 else "day" if a < b else "month"


def _parse(text: str, formats) -> str:
    """Four-digit years first: otherwise 02/03/25 is the 25th of March in the year 2."""
    long, short = (", ".join(_s(f) for f in formats if y in f) for y in ("%Y", "%y"))
    return f"CASE WHEN regexp_matches({text}, '\\d{{4}}') THEN try_strptime({text}, [{long}]) ELSE try_strptime({text}, [{short}]) END"


def _report(con, s: Sheet, c: str, name: str, read: str, lost: int, what: str, note) -> None:
    if not lost:
        return
    seen = [r[0].lstrip(NATIVE_NUMBER + NATIVE_DATE) for r in con.execute(
        f"SELECT DISTINCT {c} FROM {s.raw} WHERE {c} IS NOT NULL AND ({read}) IS NULL LIMIT 3").fetchall()]
    note("unreadable", f"{s.source}: {lost:,} value{'s' if lost > 1 else ''} in '{name}' {'are' if lost > 1 else 'is'} not {what} "
                       f"({', '.join(repr(x) for x in seen)}). Those cells count as empty.")
