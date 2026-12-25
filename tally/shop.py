"""What an owner asks, answered without AI: takings, best sellers, quiet customers, unpaid invoices.

First Tally works out which column plays which part (the sales figure, the item, the customer...). A person can
correct that. Every report is then the same few steps over one list of sale lines, so there is little to get wrong,
and two things are checked each time: that lookups repeated or lost no line, and that the parts add up to the total.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .model import Kind, SemanticModel, TallyError
from .modeler import plural, singular, words
from .phrases import MONTHS, everyday, name_forms
from .planner import FILLER, NUMBER, Reader, Stop

# Best first. A pattern is matched against the column's words, joined by spaces.
PARTS: dict[str, tuple[Kind, list[str]]] = {
    "money": (Kind.number, [
        r"(line|item) (total|amount|value)|lineitem total", r"net (sales|price|revenue|takings|turnover)|(sales?|revenue|takings|turnover)( (total|amount|value))?",
        r"(order|invoice|gross|grand) (total|amount|value)|gross|brutto(betrag|umsatz)?|gesamt(betrag|preis|summe)?|montant ttc|importe total",
        r"total( (ttc|amount|price|paid|sales|value|(inc|incl|including) (vat|tax|gst)|gross))?|(prix|precio) total|umsatz|ventas|importe|betrag|montant",
        r"amount( paid)?|value|gross (sales|takings|revenue|price)|price paid", r"net( total| amount)?|subtotal|sub total|netto(betrag|umsatz)?|montant ht|base",
        r".*\b(total|amount|montant|revenue|importe)\b.*"]),
    "quantity": (Kind.number, [r"qty|quantity|quantite|units?( sold)?|menge|anzahl|cantidad|qte|pieces|hours|count", r".*\b(qty|quantity|quantite)\b.*"]),
    "price": (Kind.number, [r"(unit|sell|selling|sale|sales|retail|list|item|lineitem) ?price|price|rate|prix( unitaire)?|precio( unitario)?|(einzel|stueck|stuck)?preis", r"item cost"]),
    "cost": (Kind.number, [r"(unit )?cost( price)?|cost each|purchase price|buy(ing)? price|prix d ?achat|coste|einkaufspreis",
                           r"cogs|cost of (goods|sales)( sold)?|(line|total) cost"]),
    "tax": (Kind.number, [r"vat|tax(es)?|sales tax|tva|iva|mw ?st|ust|gst|umsatzsteuer", r"(vat|tax|tva|gst|sales tax|mwst) (amount|total|betrag)|(total|montant) (tax|vat|tva|gst)"]),
    "refund": (Kind.number, [r"(order )?refund(ed|s)?( (amount|total))?|(amount|total) refunded|returns?( amount)?"]),
    "receipt": (Kind.text, [
        r"(receipt|order|ticket|invoice|bill|basket|check|n ticket|numero ticket|commande|facture|factura|pedido)( (no|number|id|ref|num|code))?",
        r"(transaction|sale)( (no|number|id|ref|num|code))?|(payment|appt|appointment|booking|job|charge) (no|number|id|ref|num|code)|numero|n", r"(no|n|num|numero) (ticket|commande|facture|factura|order|receipt|de factura)|num",
        r"(rechnungs?|beleg|bestell|auftrags?)(nummer|nr| nr)"]),
    "item": (Kind.text, [r"(product|item|article|menu item|dish|lineitem)( (name|title|description))?|product service",
                         r"(service|treatment)( (name|title|description))?",
                         r"designation|produit|libelle|articulo|producto|concepto|artikel|leistung|produkt|description|work done|job|sku( (description|name|title))?",
                         r"what for|work|project|task|details|particulars|services? (provided|rendered)"]),
    "category": (Kind.text, [r"(product |item |menu )?(category|categorie|categoria|kategorie)|famille|warengruppe",
                             r"(product |item )(type|group)|department|dept|group|range"]),
    "customer": (Kind.text, [r"(customer|client|cliente|kunde|buyer|company|account|guest|patient|member|contact|payer)( name)?|nom client",
                             r"bill to|sold to|billing name|shipping name", r"(customer |client |billing |buyer )?email", r"(full )?name|(pet |dog )?owner|student|pupil"]),
    "staff": (Kind.text, [r"served by|sold by|(staff|employee|cashier|seller|server|waiter|barista|stylist|therapist|technician|engineer|instructor|teacher|trainer|coach|practitioner|provider|driver|sales ?person|rep|vendeur|operator|team member|team)"
                       r"( member)?( name)?|assigned to|booked with|account manager"]),
    "payment": (Kind.text, [r"(payment|pay|tender)( (type|method|mode|name))?|paid by|mode de paiement|paiement|zahlungsart|forma de pago"]),
    "place": (Kind.text, [r"(store|shop|branch|location|site|outlet|magasin|tienda|filiale)( name)?", r"town|city|ville|region|area|country|(shipping|billing) (city|country)"]),
    "currency": (Kind.text, [r"(transaction |order |invoice )?(currency|devise|moneda|wahrung|waehrung|ccy)( code)?"]),
    "void": (Kind.text, [r"(is )?(void|voided|cancelled|canceled|deleted)( y n)?"]),
    "type": (Kind.text, [r"((transaction|event|activity|record|sale) )?type"]),
    "status": (Kind.text, [r"(order |sale |payment |invoice |financial |booking |appointment )?(status|state|statut|estado)"]),
}
NOT_MONEY = {"tax", "vat", "tva", "iva", "gst", "mwst", "discount", "remise", "rabatt", "descuento", "cost", "price", "tip", "gratuity", "qty", "quantity",
             "percent", "rate", "balance", "stock", "fee", "shipping", "delivery", "postage", "refund", "refunded", "due", "outstanding", "unpaid",
             "taxes", "compare", "hour", "cogs", "margin", "profit", "card"}
INCLUDES = {"inc", "incl", "including", "ttc", "with", "after", "less", "ex", "excl", "excluding", "before", "ht", "gross", "net"}
SALES = {"sale", "order", "receipt", "vente", "venta", "till", "takings", "po", "transaction", "commande", "booking"}
INVOICES = {"invoice", "facture", "factura", "bill", "rechnung", "rechnungen"}
OTHER = {"expense", "purchase", "supplier", "stock", "inventory", "refund", "return", "payroll", "budget", "quote", "forecast", "target"}
CANCELLED = r"cancel.*|void.*|annul.*|storn.*|declin.*|failed|abandoned|deleted|draft|entwurf|quote|written off|no.?show.*|did ?n.?t (show|turn up)|did not (show|attend|turn up)|dna"
NO_SHOW = r"(client |customer )?(no.?show(ed)?|did ?n.?t (show|turn up|come)|did not (show|attend|turn up)|dna|(late )?cancel+(ed|led)?)( .*)?"
REFUNDED = r"(fully )?refund(ed)?|returned|erstattet|rembourse"
SETTLED = r"y|yes|true|1|x|ok|(fully |already )?(paid|settled)( in full)?|closed|complete.*|paye(e)?|regle(e)?|bezahlt|beglichen|pagad[oa]|cobrad[oa]"
OPEN = (r"envoye(e)?|emise?|a regler|due soon|n|no|false|0|(not |un)paid.*|.*\b(open|overdue|outstanding|due|pending|sent|late|awaiting|unpaid|viewed|owing|owed|part(ial(ly)?|ly)?( |-)?"
        r"(paid|payment)?)\b.*|impaye.*|non paye.*|en retard|a payer|en attente|offen|ausstehend|uberfallig|überfällig|pendiente|impagad.*")
# Not sold yet: a checkout nobody paid, or a booking still to come.
NOT_YET = r"pending.*|on.?hold|awaiting.*|booked|scheduled|upcoming|tentative|requested|checkout.?draft|denied|reversed|incomplete|requires.*"
YES = r"y|yes|true|1|x|void(ed)?|cancell?ed|deleted"
BACK = r".*(refund|return|chargeback|reversal|erstattung|avoir|credit (memo|note)).*"
# Lines of a payment account that move money without selling anything.
MOVES = (r"(?!.*refund).*(withdraw|transfer|payout|bank deposit|bill user|bill payment|\bfees?\b|\bhold\b|reserve|conversion|top.?up|loan"
         r"|expense|purchase|supplier).*")
PROCESSOR = r".*(checkout|withdraw|preapproved|payout).*"
PARTLY = r".*\bpart.*"
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
Measure = Literal["sales", "quantity", "orders", "basket", "margin", "tax", "customers", "refunds", "refunded", "pieces", "products", "net"]
By = Literal["day", "week", "month", "quarter", "year", "weekday", "hour", "item", "category", "customer", "staff", "payment", "place", "currency", "weekpart"]
TIME = ("day", "week", "month", "quarter", "year")
SAY = {"sales": "Sales", "quantity": "Units sold", "orders": "Number of sales", "basket": "Average sale", "margin": "Margin", "tax": "Tax", "customers": "Customers",
       "refunds": "Refunds", "refunded": "Number of refunds", "net": "Sales before tax", "pieces": "Items per sale", "products": "Different products sold"}
MANY = "\x1f"  # between two names that are wanted side by side


class Period(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    end: date  # not included


class Report(BaseModel):
    """One of Tally's own reports."""
    model_config = ConfigDict(extra="forbid")
    kind: Literal["figure", "split", "quiet", "unpaid", "largest", "share", "new", "seen", "together", "repeat", "ahead", "undone",
                  "left", "settled", "unsent", "names", "days", "ratio", "listed", "paydays", "used"] = "figure"
    measure: Measure = "sales"
    by: By | None = None
    then: By | None = None  # split each of those again
    period: Period | None = None
    against: Period | None = None  # a second period to compare with
    where: dict[By, str] = Field(default_factory=dict)
    without: dict[By, str] = Field(default_factory=dict)
    hours: tuple[int, int] | None = None  # from this hour, up to but not including that one
    per: Literal["day", "week", "month", "customer"] | None = None  # an average per day the shop was open, and so on
    lowest: bool = False
    limit: int | None = Field(default=None, ge=-1, le=2000)
    days: int = Field(default=90, ge=1, le=3650)  # how long a customer has been quiet
    overdue: bool = False
    named: str | None = Field(default=None, max_length=200)  # another column of the list, standing in for the category
    status: list[Literal["cancelled", "no-show", "failed", "pending"]] = Field(default_factory=list)
    older: int | None = Field(default=None, ge=0, le=3650)  # unpaid for longer than this many days
    over: float | None = None  # only days or customers above this figure
    how: Literal["share", "after", "average"] | None = None  # another figure set against the sales
    note: str | None = Field(default=None, max_length=300)  # how a word was understood, said with the answer
    spending: bool = False  # about the list of expenses, not the sales
    column: str | None = Field(default=None, max_length=200)  # another figure of the sales list, such as tips, in place of sales


@dataclass
class Part:
    table: str
    column: str
    via: str = ""  # the column of the sales table that leads there


@dataclass
class Shop:
    table: str
    date: str
    parts: dict[str, Part] = field(default_factory=dict)
    hour: str | None = None
    invoices: dict | None = None
    per_order: bool = False  # the sales figure is the whole order's, so it counts once per order
    restarts: bool = False  # receipt numbers begin again each day
    refunds_offset: bool = False  # refunds are lines with negative amounts
    with_tax: bool | None = None
    leave: list[tuple[str, str, bool]] = field(default_factory=list)  # (column, pattern, only if negative): lines that aren't sales
    back: str | None = None  # the column that says a line is a refund
    back_positive: bool = False  # those lines have positive amounts
    back_units: bool = False  # and positive quantities
    currencies: list[str] = field(default_factory=list)  # most used first, only if there are several
    missed: list[str] = field(default_factory=list)  # words of the last question that had no meaning here
    cost_line: bool = False  # the cost is for the whole line, not for one piece
    until: date | None = None  # later lines are bookings still to come
    whole: set[str] = field(default_factory=set)  # other figures that belong to the whole order
    labels: dict[str, str] = field(default_factory=dict)  # what a part is called here, if not by its usual name
    source: str | None = None  # SQL for the list, when it is put together from two tables
    detail: Shop | None = None  # the lines of each order, when those are a table of their own
    expenses: Shop | None = None
    monthly: bool = False  # one line per month, so there are no days or single sales in it

    def has(self, what: str) -> bool:
        p = self.parts
        sales = "money" in p or "price" in p and "quantity" in p
        if self.monthly and what in ("orders", "basket", "weekday", "day", "week", "hour", "weekpart", "pieces"):
            return False
        return {"sales": sales, "orders": True, "basket": sales, "refunds": sales, "refunded": sales,
                "pieces": "quantity" in p and "receipt" in p, "products": "item" in p, "weekpart": True, "item": "item" in p or bool(self.detail),
                "net": sales and (self.with_tax is False or bool(self.with_tax) and "tax" in p and "refund" not in p and p["tax"].table == self.table),
                "quantity": "quantity" in p or bool(self.detail and "quantity" in self.detail.parts),
                "margin": "cost" in p and sales and ("quantity" in p or self.line_cost), "tax": "tax" in p, "customers": "customer" in p,
                "hour": bool(self.hour), "weekday": True, **dict.fromkeys(TIME, True)}.get(what, what in p or what == "category" and bool(self.detail and "category" in self.detail.parts))

    def part(self, what: str) -> Part | None:
        return self.parts.get(what) or (self.detail.parts.get(what) if self.detail and what in ("item", "category") else None)

    @property
    def line_cost(self) -> bool:
        """'COGS' is what the whole line cost, a 'cost price' is for one piece."""
        return self.cost_line or "cost" in self.parts and bool(re.fullmatch(PARTS["cost"][1][1], " ".join(words(self.parts["cost"].column))))


# -- which column is which --------------------------------------------------------------------------
def _norm(table: str, column: str, strip: bool = True) -> str:
    ws = [w for w in words(column)]
    own = {singular(w) for w in words(table)}
    if strip and len(ws) > 1 and singular(ws[0]) in own and ws[0] not in ("sale", "sales"):
        ws = ws[1:]
    return " ".join(ws)


def _score(what: str, table: str, column) -> int:
    kind, patterns = PARTS[what]
    if column.kind is not kind and not (what == "receipt" and column.kind is Kind.number):
        return 0
    names = {_norm(table, column.name), _norm(table, column.name, False)}
    if what == "money":
        ws = {singular(w) for w in words(column.name)} | set(words(column.name))
        wrong = NOT_MONEY & ws
        # "Total tax" is tax, but "total inc tax" and "total price" are sales.
        if wrong and not (ws & INCLUDES and "total" in ws or wrong == {"price"} and ws & {"total", "paid", "net", "gross"}):
            return 0
    return max((len(patterns) - i for i, p in enumerate(patterns) for n in names if re.fullmatch(p, n)), default=0)


def candidates(model: SemanticModel, shop_table: str, what: str) -> list[Part]:
    """Columns that could play this part, best first: in the sales table, or one lookup away."""
    t, out = model.table(shop_table), []
    if what == "receipt" and any(c.name.startswith("lineitem_") for c in t.columns):  # Shopify calls the order number "Name"
        out += [(99, Part(t.name, c.name)) for c in t.columns if c.name == "name"]
    for c in t.columns:
        if (s := _score(what, t.name, c)) and c.role != "date":
            # A product known only by its name is both the link and the name.
            linked = any((r.table, r.column) == (t.name, c.name) and (model.table(r.to_table).label or c.kind is not Kind.text)
                         for r in model.relationships)
            if not (linked and what != "receipt"):
                out.append((s * 2 + 1, Part(t.name, c.name)))
    if what not in ("money", "quantity", "tax", "receipt", "staff", "payment", "status", "type", "void", "currency"):
        for r in (r for r in model.relationships if r.table == t.name):
            other = model.table(r.to_table)
            noun = " ".join(words(other.noun))
            for c in other.columns:
                own = other.label == c.name and what in ("item", "customer", "staff", "place") and re.fullmatch(PARTS[what][1][0], noun)
                if own or what in ("category", "cost", "price", "place") and _score(what, other.name, c):
                    out.append((20 if own else 2, Part(other.name, c.name, r.column)))
    out.sort(key=lambda x: -x[0])
    return [p for _, p in out]


NOT_SALE_DAY = {"due", "paid", "payment", "shipped", "shipping", "fulfilled", "delivered", "delivery", "cancelled", "canceled", "refunded", "expiry",
                "birth", "echeance", "vencimiento", "falligkeitsdatum", "falligkeit", "faellig", "fallig", "updated", "modified", "printed", "exported"}


def _days(model: SemanticModel, t) -> list[str]:
    """Date columns, the likeliest day of sale first."""
    dates = [c.name for c in t.columns if c.kind is Kind.date]
    return sorted(dates, key=lambda c: (bool(NOT_SALE_DAY & set(words(c))), c != t.date))


def detect(model: SemanticModel, chosen: dict[str, str] | None = None, con=None) -> Shop | None:
    """The sales list and its parts, or None when this isn't that kind of data."""
    best = None
    picked = (chosen or {}).get("money", "").partition(".")[0]
    for t in model.tables:
        dates = _days(model, t)
        if t.name == picked and dates and t.rows:
            best = (99, t)  # a person said where the sales are
            break
        if not dates or not t.rows:
            continue
        ws = {singular(w) for w in words(t.name)}
        money = candidates(model, t.name, "money") or (
            candidates(model, t.name, "quantity") and candidates(model, t.name, "price"))
        about = [w for w in ("item", "customer", "quantity") if candidates(model, t.name, w)]
        if not money and {"customer", "item"} <= set(about) and "quantity" not in about:
            money = candidates(model, t.name, "price")  # a list of bookings or jobs, each with its price
        # A list of invoices is the sales of a business that has no till.
        billed = bool(ws & INVOICES or any({"due", "falligkeitsdatum", "vencimiento", "echeance"} & set(words(d)) for d in dates))
        if not money or not (about or ws & SALES) or ws & OTHER or ws & {"cost"}:
            continue
        if not (ws & (SALES - {"transaction"}) or {"item", "quantity"} & set(about) or billed
                or "customer" in about and candidates(model, t.name, "currency")):
            continue
        score = 3 * bool(ws & SALES) + len(about) + bool(t.date) - 10 * billed
        if best is None or score > best[0]:
            best = (score, t)
    invoices = _invoices(model)
    if not best:
        return Shop("", "", invoices=invoices) if invoices else None
    t = best[1]
    shop = Shop(t.name, _days(model, t)[0], invoices=invoices)
    said = (chosen or {}).get("date", "").partition(".")
    if said[0] == t.name and any(c.name == said[2] and c.kind is Kind.date for c in t.columns):
        shop.date = said[2]
    taken: set[tuple[str, str]] = set()
    for what in PARTS:
        said = (chosen or {}).get(what)
        if said == "":
            continue
        found = candidates(model, t.name, what)
        if said:
            table, _, column = said.partition(".")
            via = next((r.column for r in model.relationships if (r.table, r.to_table) == (t.name, table)), "")
            ok = any(x.name == table and any(c.name == column for c in x.columns) for x in model.tables)
            found = [Part(table, column, via)] if ok and (table == t.name or via) else found
        for p in found:
            if (p.table, p.column) not in taken or said:
                shop.parts[what] = p
                taken.add((p.table, p.column))
                break
    if "money" not in shop.parts and "quantity" not in shop.parts and "price" in shop.parts and (chosen or {}).get("money") != "":
        shop.parts["money"] = shop.parts.pop("price")
    names = {c.name for c in t.columns}
    shop.hour = f"{shop.date}_hour" if f"{shop.date}_hour" in names else next(
        (c.name for c in t.columns if c.name.endswith("_hour") and c.kind is Kind.text), None)
    if con is not None:
        _look(con, model, shop, chosen or {})
    if con is not None:
        shop.detail = _lines_apart(con, model, shop)
    shop.expenses = _expenses(model, shop)
    return shop


def _look(con, model, shop: Shop, chosen: dict) -> None:
    """What names can't tell, the figures can: whole-order amounts, receipt numbers that restart, refunds, tax."""
    p, t = shop.parts, _q(shop.table)

    def one(sql):
        return con.execute(sql).fetchone()
    _kept_by_hand(model, shop, one)
    _line_or_unit(p, shop, chosen, one)
    _cost_of_what(p, shop, one)
    _which_lines(con, model, shop)
    receipt = p.get("receipt")
    if receipt:
        spread, n, many = one(f"SELECT COUNT(*) FILTER (WHERE d > 1), COUNT(*), COUNT(*) FILTER (WHERE k > 1) FROM (SELECT COUNT(DISTINCT CAST("
                              f"{_q(shop.date)} AS DATE)) AS d, COUNT(*) AS k FROM {t} WHERE {_q(receipt.column)} IS NOT NULL GROUP BY {_q(receipt.column)})")
        shop.restarts = spread >= 0.2 * max(1, n) and spread > 0
        if many:
            order = f"{_q(receipt.column)}{f', CAST({_q(shop.date)} AS DATE)' if shop.restarts else ''}"

            def whole_order(column, least=2):
                """The same amount on each line of an order, or only on its first line."""
                same, orders, blank = one(
                    f"SELECT COUNT(*) FILTER (WHERE v = 1), COUNT(*), COUNT(*) FILTER (WHERE v = 1 AND f = 1) FROM (SELECT COUNT(DISTINCT {_q(column)}) AS v, "
                    f"COUNT({_q(column)}) AS f FROM {t} WHERE {_q(receipt.column)} IS NOT NULL GROUP BY {order} HAVING COUNT(*) > 1)")
                return orders >= least and same >= 0.95 * orders or orders == same == blank > 0
            money = p.get("money")
            if money and money.table == shop.table and whole_order(money.column):
                # A figure for the line itself is better, if there is one.
                line = next((c for c in candidates(model, shop.table, "money") if "line" in words(c.column) or "item" in words(c.column)), None)
                if line and "money" not in chosen and not whole_order(line.column):
                    p["money"] = line
                else:
                    shop.per_order = True
            for c in model.table(shop.table).columns:
                if c.kind is Kind.number and {"order", "shipping", "delivery", "postage"} & set(words(c.name)) and whole_order(c.name, 1 if "order" in words(c.name) else 2):
                    shop.whole.add(c.name)
            if money and money.table == shop.table and not shop.per_order:
                _once_per_order(model, shop, order, one, "tax" in chosen)
    status, money, tax = p.get("status"), p.get("money"), p.get("tax")
    if status and money and status.table == money.table == shop.table and not shop.refunds_offset:
        shop.refunds_offset = one(f"SELECT COUNT(*) FROM {t} WHERE {_is(status.column, REFUNDED)} AND {_q(money.column)} < 0")[0] > 0
    if tax and money and tax.table == money.table == shop.table and shop.with_tax is None:
        others = [c.name for c in model.table(shop.table).columns if c.kind is Kind.number and c.name not in (money.column, tax.column)]
        m, x = _q(money.column), _q(tax.column)
        real = f"{x} IS NOT NULL AND {x} <> 0"
        for o in map(_q, others):
            less, more, n = one(f"SELECT COUNT(*) FILTER (WHERE abs({m} - {x} - {o}) < 0.02), COUNT(*) FILTER (WHERE abs({m} + {x} - {o}) < 0.02), "
                                f"COUNT(*) FROM {t} WHERE {real} AND {m} IS NOT NULL AND {o} IS NOT NULL")
            if n and max(less, more) >= 0.9 * n:
                shop.with_tax = less > more
                break
    if shop.with_tax is None and money:
        ws = set(words(money.column))
        shop.with_tax = (True if ws & {"ttc", "inc", "incl", "including", "bruttobetrag", "brutto"} else
                         False if ws & {"net", "ht", "netto", "nettobetrag", "ex", "excl", "excluding"} else None)


def _kept_by_hand(model: SemanticModel, shop: Shop, one) -> None:
    """A diary has 'Paid' with cash or card in it, and 'no show' among the notes."""
    used = {x.column for x in shop.parts.values() if x.table == shop.table}
    for c in model.table(shop.table).columns:
        if c.kind is not Kind.text or c.name in used:
            continue
        ways = r"cash|card|(credit|debit) card|bank( transfer)?|transfer|cheque|check|paypal|venmo|zelle|cash ?app|bacs|contactless|invoice"
        pay, gone, n = one(f"SELECT COUNT(*) FILTER (WHERE {_is(c.name, ways)}), COUNT(*) FILTER (WHERE {_is(c.name, NO_SHOW)}), COUNT({_q(c.name)}) FROM {_q(shop.table)}")
        if "payment" not in shop.parts and n and pay >= 0.8 * n:
            shop.parts["payment"] = Part(shop.table, c.name)
        elif "status" not in shop.parts and gone and re.search(r"note|comment|remark|status|outcome|attend|paid|result", c.name):
            shop.parts["status"] = Part(shop.table, c.name)


def _once_per_order(model: SemanticModel, shop: Shop, order: str, one, tax_chosen: bool) -> None:
    """Total and TaxTotal of an invoice are written again on each of its lines, whatever they are called."""
    p, t = shop.parts, _q(shop.table)
    m, no = _q(p["money"].column), _q(p["receipt"].column)

    def repeated(column: str) -> bool:
        x = _q(column)
        same, n = one(f"SELECT COUNT(*) FILTER (WHERE v = 1 AND f = k), COUNT(*) FROM (SELECT COUNT(DISTINCT {x}) AS v, COUNT({x}) AS f, COUNT(*) AS k FROM {t} "
                      f"WHERE {no} IS NOT NULL GROUP BY {order} HAVING COUNT(DISTINCT abs({m})) > 1 AND max(abs({x})) > 0)")
        return n >= 3 and same >= 0.95 * n
    skip = {part.column for k, part in p.items() if k in ("money", "quantity", "price", "receipt") and part.table == shop.table}
    for c in model.table(shop.table).columns:
        if c.kind is Kind.number and c.name not in skip and not re.search(KEYLIKE, c.name) and repeated(c.name):
            shop.whole.add(c.name)
    tax = p.get("tax")
    if tax and tax.table == shop.table and tax.column in shop.whole and not tax_chosen:
        line = next((x for x in candidates(model, shop.table, "tax") if x.table == shop.table and x.column not in shop.whole), None)
        p["tax"] = tax = line or tax
    if not tax or tax.table != shop.table:
        return
    # The lines of an invoice add up to its total either with the tax or without it.
    x = f"max({_q(tax.column)})" if tax.column in shop.whole else f"sum({_q(tax.column)})"
    for c in sorted(shop.whole - {tax.column}):
        incl, excl, n = one(f"SELECT COUNT(*) FILTER (WHERE abs(m - o) < 0.05), COUNT(*) FILTER (WHERE abs(m + x - o) < 0.05), COUNT(*) FROM (SELECT sum({m}) AS m, {x} AS x, "
                            f"max({_q(c)}) AS o FROM {t} WHERE {no} IS NOT NULL GROUP BY {order} HAVING abs({x}) > 0.05)")
        if n >= 3 and max(incl, excl) >= 0.9 * n:
            shop.with_tax = incl > excl
            return


def _line_or_unit(p: dict, shop: Shop, chosen: dict, one) -> None:
    """'Price' next to 'Qty' can be for one piece or for the line. Lines with several pieces tell which."""
    if "quantity" not in p or "item" not in p or any(p[k].table != shop.table for k in ("quantity", "item")):
        return
    what = "money" if "money" in p and "price" in words(p["money"].column) and "total" not in words(p["money"].column) else (
        "price" if "money" not in p and "price" in p and p["price"].table == shop.table else None)
    if not what or {"money", "price"} & set(chosen):
        return
    x, q, i, t = _q(p[what].column), _q(p["quantity"].column), _q(p["item"].column), _q(shop.table)
    unit, line = one(f"SELECT COUNT(*) FILTER (WHERE abs({x} - single) < 0.01), COUNT(*) FILTER (WHERE abs({x} - single * {q}) < 0.01) FROM {t} JOIN "
                     f"(SELECT {i} AS _i, mode({x}) AS single FROM {t} WHERE {q} = 1 AND {x} > 0 GROUP BY 1) ON _i = {i} WHERE {q} > 1")
    if what == "money" and unit > line:
        p["price"] = p.pop("money")
    elif what == "price" and line > unit:
        p["money"] = p.pop("price")


def _lines_apart(con, model: SemanticModel, shop: Shop) -> Shop | None:
    """Orders in one table and their products in another: the products get the order's day and customer."""
    if "item" in shop.parts:
        return None
    for link in (x for x in model.relationships if x.to_table == shop.table):
        t = model.table(link.table)
        parts = {k: found[0] for k in ("item", "quantity", "price", "money", "cost", "category") if (found := [p for p in candidates(model, t.name, k) if p.table == t.name])}
        if "item" not in parts or not ({"money"} <= set(parts) or {"price", "quantity"} <= set(parts)):
            continue
        own = {c.name for c in t.columns}
        mine = {k: p for k, p in shop.parts.items() if p.table == shop.table and k in ("customer", "staff", "payment", "place", "status", "type", "void", "currency", "receipt")}
        cols = dict.fromkeys([shop.date, *(p.column for p in mine.values()), *([shop.hour] if shop.hour else [])])
        names = {c: c if c not in own else f"order_{c}" for c in cols}
        shown, more = [f"_p.{_q(c)} AS {_q(n)}" for c, n in names.items()], ""
        far = {k: p for k, p in shop.parts.items() if p.via and k in ("customer", "staff", "place") and k not in parts}
        for i, (k, p) in enumerate(far.items()):  # the customer's name may be in a third table
            key = next(x.to_column for x in model.relationships if (x.table, x.column, x.to_table) == (shop.table, p.via, p.table))
            more += f" LEFT JOIN {_q(p.table)} AS _x{i} ON _x{i}.{_q(key)} = _p.{_q(p.via)}"
            shown.append(f"_x{i}.{_q(p.column)} AS {_q(f'order_{k}')}")
            parts[k] = Part(t.name, f"order_{k}")
        source = (f"(SELECT _c.*, _c.rowid AS rowid, {', '.join(shown)} FROM {_q(t.name)} AS _c "
                  f"JOIN {_q(shop.table)} AS _p ON _p.{_q(link.to_column)} = _c.{_q(link.column)}{more})")
        parts |= {k: Part(t.name, names[p.column]) for k, p in mine.items() if k not in parts}
        out = Shop(t.name, names[shop.date], parts, hour=names.get(shop.hour), source=source, currencies=shop.currencies, monthly=shop.monthly,
                   leave=[(names.get(c, c), x, m) for c, x, m in shop.leave if c in names and not m])
        both = [_worth(con, x) for x in (out, shop)]
        out.with_tax = None if not all(both) else True if abs(both[0] - both[1]) < 0.005 * abs(both[1]) and shop.with_tax else False if shop.with_tax and both[0] < both[1] else None
        return out
    return None


def _worth(con, shop: Shop) -> float:
    p = shop.parts
    x = _q(p["money"].column) if "money" in p else f"{_q(p['price'].column)} * {_q(p['quantity'].column)}"
    return float(con.execute(f"SELECT sum({x}) FROM {_from(shop)} AS s").fetchone()[0] or 0)


def _expenses(model: SemanticModel, shop: Shop) -> Shop | None:
    for t in model.tables:
        ws = {singular(w) for w in words(t.name)}
        dates = _days(model, t)
        money = [p for k in ("money", "cost", "price") for p in candidates(model, t.name, k) if p.table == t.name]
        if t.name == shop.table or not dates or not money or not ws & {"expense", "purchase", "spending", "outgoing", "cost", "expenditure", "depense", "gasto", "ausgabe"}:
            continue
        parts = {"money": money[0]}
        for k in ("category", "item", "payment"):
            if found := [p for p in candidates(model, t.name, k) if p.table == t.name]:
                parts[k] = found[0]
        vendor = next((c.name for c in t.columns if c.kind is Kind.text and re.fullmatch(r"(supplier|vendor|payee|merchant|shop|store|paid to|fournisseur|from)( name)?", " ".join(words(c.name)))), None)
        if vendor:
            parts["place"] = Part(t.name, vendor)
        return Shop(t.name, dates[0], parts, labels={"sales": "Spent", "place": "Supplier", "orders": "Number of expenses", "basket": "Average expense"})
    return None


def _cost_of_what(p: dict, shop: Shop, one) -> None:
    """'Cost' next to 'Qty' can be for one piece too. The same item bought in ones and in threes tells."""
    if not {"cost", "quantity"} <= set(p) or any(p[k].table != shop.table for k in ("cost", "quantity")) or shop.line_cost:
        return
    x, q, t = _q(p["cost"].column), _q(p["quantity"].column), _q(shop.table)
    if "item" in p and p["item"].table == shop.table:
        i = _q(p["item"].column)
        unit, line = one(f"SELECT COUNT(*) FILTER (WHERE abs({x} - single) < 0.02 * {q}), COUNT(*) FILTER (WHERE abs({x} - single * {q}) < 0.02 * {q}) FROM {t} JOIN "
                         f"(SELECT {i} AS _i, median({x}) AS single FROM {t} WHERE {q} = 1 AND {x} > 0 GROUP BY 1) ON _i = {i} WHERE {q} > 1 AND {x} > 0")
        if unit != line:
            shop.cost_line = line > unit
            return
    if "money" in p and p["money"].table == shop.table:  # hardly any shop sells everything below cost
        m = _q(p["money"].column)
        each, whole = one(f"SELECT sum({m} - {q} * {x}), sum({m} - {x}) FROM {t} WHERE {x} IS NOT NULL")
        shop.cost_line = each is not None and each < 0 < whole


def _which_lines(con, model, shop: Shop) -> None:
    """Payments still pending, bank transfers and voided lines aren't sales, and pounds can't be added to dollars."""
    p, t = shop.parts, _q(shop.table)
    here = {k: _q(p[k].column) for k in ("status", "type", "void", "money", "currency", "quantity") if k in p and p[k].table == shop.table}
    if "void" in here:
        shop.leave.append((p["void"].column, YES, False))
    if "type" in here:
        kinds = [v for (v,) in con.execute(f"SELECT DISTINCT lower(trim({here['type']})) FROM {t} WHERE {here['type']} IS NOT NULL LIMIT 200").fetchall()]
        if len(kinds) < 60:
            c = p["type"].column
            shop.leave.append((c, CANCELLED, False))
            if any(re.fullmatch(MOVES, v) for v in kinds) and not all(re.fullmatch(MOVES, v) for v in kinds):
                shop.leave += [(c, v, False) for v in (re.escape(v).replace("\\ ", " ") for v in kinds if re.fullmatch(MOVES, v))]
            if "money" in here and any(re.fullmatch(PROCESSOR, v) for v in kinds):  # money going out isn't a sale
                shop.leave += [(c, re.escape(v).replace("\\ ", " "), True) for v in kinds if not re.fullmatch(MOVES, v) and not re.fullmatch(BACK, v)]
            if "money" in here and any(re.fullmatch(BACK, v) for v in kinds):
                shop.back = c
                shop.refunds_offset = True
                shop.back_positive = con.execute(f"SELECT COUNT(*) FROM {t} WHERE {_is(c, BACK)} AND {here['money']} > 0").fetchone()[0] > 0
                if "quantity" in here:
                    shop.back_units = con.execute(f"SELECT COUNT(*) FROM {t} WHERE {_is(c, BACK)} AND {here['quantity']} > 0").fetchone()[0] > 0
    billed = shop.invoices and shop.invoices["table"] == shop.table
    if "status" in here and not billed and "financial" not in words(p["status"].column):
        c = p["status"].column
        waiting, n = con.execute(f"SELECT COUNT(*) FILTER (WHERE {_is(c, NOT_YET)}), COUNT(*) FROM {t}").fetchone()
        done = con.execute(f"SELECT COUNT(*) FROM {t} WHERE {_is(c, 'complete.*|done|finished|attended')}").fetchone()[0]
        if 0 < waiting < 0.7 * n or done:  # next to 'completed', 'confirmed' is only a promise
            shop.leave.append((c, NOT_YET + ("|confirmed|arrived|checked.?in" if done else ""), False))
    if "currency" in here:
        found = [v for (v,) in con.execute(f"SELECT upper(trim({here['currency']})) FROM {t} WHERE {here['currency']} IS NOT NULL GROUP BY 1 "
                                           "ORDER BY COUNT(*) DESC, 1").fetchall()]
        shop.currencies = found if len(found) > 1 else []
    d = f"CAST({_q(shop.date)} AS DATE)"
    first, n = con.execute(f"SELECT COUNT(*) FILTER (WHERE day({d}) = 1), COUNT(DISTINCT {d}) FROM {t} WHERE {d} IS NOT NULL").fetchone()
    total = con.execute(f"SELECT COUNT({d}) FROM {t}").fetchone()[0]
    shop.monthly = n >= 3 and first == total


def _dropped(shop: Shop, refunds: bool = False) -> list[tuple[str, str, bool]]:
    """Every reason for a line not to be a sale: (column, what it says, only when the amount is negative)."""
    status = shop.parts.get("status")
    out = [x for x in shop.leave if not (refunds and (x[1] == CANCELLED or x[1].startswith(NOT_YET)))]
    if status and status.table == shop.table and not refunds:
        out.append((status.column, _left_out(shop), False))
    return out


def _bare(text) -> str:
    """Lower case without accents, so 'Payée' is 'payee'."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(text).strip().lower()) if not unicodedata.combining(c))


def _is(column: str, pattern: str, alias: str = "") -> str:
    return f"coalesce(regexp_full_match(strip_accents(lower(trim({alias}{_q(column)}))), {_s(_bare(pattern))}), false)"


def _invoices(model: SemanticModel) -> dict | None:
    for t in model.tables:
        ws = {singular(w) for w in words(t.name)}
        due = next((c.name for c in t.columns if c.kind is Kind.date and
                    {"due", "falligkeitsdatum", "fallig", "vencimiento", "echeance"} & set(words(c.name))), None)
        money = candidates(model, t.name, "money")
        numbers = [c.name for c in t.columns if c.kind is Kind.number]

        def gross(p):  # what is owed includes the tax
            ws = set(words(p.column))
            return (bool(ws & {"net", "netto", "nettobetrag", "ht", "subtotal", "base"}), -bool({"gross", "ttc", "total", "inc", "bruttobetrag"} & ws))
        money.sort(key=gross)
        status = next((c for c in t.columns if c.kind is Kind.text and _score("status", t.name, c)), None)
        flag = next((c for c in t.columns if c.kind is Kind.text and re.fullmatch(r"(is )?(paid|settled|pagado|paye|bezahlt)( y n)?", " ".join(words(c.name)))), None)
        paid = next((c.name for c in t.columns if c.kind is Kind.date and {"paid", "payment"} & set(words(c.name))), None)
        left = next((n for n in numbers if {"outstanding", "unpaid", "owed", "owing", "remaining"} & set(words(n))
                     or re.fullmatch(r"(open |invoice )?balance( due)?|(invoice |order )?(amount|total) due|due( amount)?|left to pay", " ".join(words(n)))), None)
        sofar = next((n for n in numbers if re.fullmatch(r"(invoice |order )?(amount |total )?paid( amount| to date| so far)?|deposit|payments?( received)?", " ".join(words(n)))), None)
        if flag and not (flag.values and all(re.fullmatch(f"{SETTLED}|{OPEN}", _bare(v)) for v in flag.values)):
            flag = None
        if not money or not (ws & INVOICES or due or flag and candidates(model, t.name, "customer")) or ws & OTHER:
            continue
        status = status or flag
        said = [_bare(v) for v in (status.values if status else [])]
        if not (status and (status is flag or any(re.fullmatch(OPEN, v) for v in said)) or paid or left):
            continue
        who = next((Part(t.name, p.column) for p in candidates(model, t.name, "customer") if p.table == t.name), None)
        for r in (r for r in model.relationships if r.table == t.name):
            other = model.table(r.to_table)
            if other.label and re.fullmatch(PARTS["customer"][1][0], " ".join(words(other.noun))):
                who = Part(other.name, other.label, r.column)
        number = next((p.column for p in candidates(model, t.name, "receipt") if p.table == t.name), None) or t.key
        coin = next((p.column for p in candidates(model, t.name, "currency") if p.table == t.name), None)
        return dict(table=t.name, day=next((d for d in _days(model, t) if d != due and d != paid), None), currency=coin, money=next((m.column for m in money if m.column != left), left), due=due, status=status.name if status else None,
                    flag=status is not None and status is flag, paid=paid, left=left, sofar=sofar, who=who, number=number,
                    unknown=[v for v in said if v and not any(re.fullmatch(x, v) for x in (OPEN, SETTLED, CANCELLED, REFUNDED))])
    return None


def choices(model: SemanticModel, shop: Shop | None) -> list[dict]:
    """For the page: what each part was taken to be, and what else it could be."""
    if not shop or not shop.table:
        # Tally couldn't tell, so a person can: the longest list with dates and numbers.
        fit = [t for t in model.tables if t.rows and _days(model, t) and any(c.kind is Kind.number for c in t.columns)]
        if not fit:
            return []
        t = max(fit, key=lambda t: t.rows)
        shop = Shop(t.name, _days(model, t)[0])
    names = dict(money="Sales figure", quantity="Quantity", item="Product or service", category="Category", customer="Customer",
                 receipt="Receipt or order number", staff="Staff member", payment="Payment type", cost="What it costs you",
                 tax="Tax", place="Place", refund="Refunded amount", price="Price of one")
    near = [shop.table, *(r.to_table for r in model.relationships if r.table == shop.table)]
    dates = [c.name for c in model.table(shop.table).columns if c.kind is Kind.date]
    out = [dict(part="date", label="Day of the sale", value=f"{shop.table}.{shop.date}", options=[f"{shop.table}.{d}" for d in dates])]
    for what, label in names.items():
        kind = PARTS[what][0]
        options = [f"{t.name}.{c.name}" for n in dict.fromkeys(near) for t in [model.table(n)] for c in t.columns
                   if (c.kind is kind or what == "receipt" and c.kind is Kind.number) and (
                       n == shop.table or what not in ("money", "quantity", "tax", "receipt"))]
        p = shop.parts.get(what)
        if options:
            out.append(dict(part=what, label=label, value=f"{p.table}.{p.column}" if p else "", options=options))
    return out


def basis(shop: Shop) -> str:
    """Which column 'sales' means, said with every sales figure."""
    m = shop.parts.get("money")
    if "sales" in shop.labels:
        return f"What you spent is the column '{m.column.replace('_', ' ')}' of '{shop.table}'."
    if not m and "price" not in shop.parts:
        return ""
    if not m:
        return f"Sales here are '{shop.parts['quantity'].column.replace('_', ' ')}' × '{shop.parts['price'].column.replace('_', ' ')}'."
    tax = {True: ", which includes tax", False: ", before tax", None: ""}[shop.with_tax]
    once = ", counted once per order" if shop.per_order else ""
    if shop.invoices and shop.invoices["table"] == shop.table:
        once += ", paid or not"
    return f"Sales here are the column '{m.column.replace('_', ' ')}'{tax}{once}."


# -- calculating ------------------------------------------------------------------------------------
def _from(shop: Shop) -> str:
    return shop.source or _q(shop.table)


def _q(n: str) -> str:
    return '"' + n.replace('"', '""') + '"'


def _s(v) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _same(expr: str) -> str:
    """'alice morgan ' and 'Alice  Morgan' are one person."""
    return f"lower(trim(regexp_replace({expr}, '\\s+', ' ', 'g')))"


def lines(model: SemanticModel, shop: Shop, by_line: bool = False, refunds: bool = False, column: str | None = None) -> str:
    """One row per sale line, with the parts under fixed names. Cancelled sales are left out.

    `by_line` values each line on its own, for questions about products when the sales figure is the whole order's.
    `refunds` puts the money given back in the place of sales."""
    p, joins, shown = shop.parts, {}, [f"CAST(s.{_q(shop.date)} AS DATE) AS day"]

    def ref(part: Part) -> str:
        if part.table == shop.table:
            return f"s.{_q(part.column)}"
        joins.setdefault((part.table, part.via), f"l{len(joins) + 1}")
        return f"{joins[part.table, part.via]}.{_q(part.column)}"
    receipt = ref(p["receipt"]) if "receipt" in p else ""
    order = f"{receipt}, CAST(s.{_q(shop.date)} AS DATE)" if shop.restarts else receipt

    def once(x: str) -> str:
        return f"CASE WHEN {receipt} IS NULL OR row_number() OVER (PARTITION BY {order} ORDER BY {x} IS NULL, s.rowid) = 1 THEN {x} END"
    status = p["status"].column if "status" in p and p["status"].table == shop.table else None
    value = f"{ref(p['price'])} * {ref(p['quantity'])}" if "price" in p and "quantity" in p else None
    if column:
        value = f"s.{_q(column)}"
        value = once(value) if shop.per_order or column in shop.whole and receipt else value
    elif "money" in p and not (by_line and shop.per_order):
        value = ref(p["money"])
        if shop.back:
            value = f"CASE WHEN {_is(shop.back, BACK, 's.')} THEN -abs({value}) ELSE {value} END"
        back = f"abs({ref(p['refund'])})" if "refund" in p else None
        if refunds:
            value = back or (f"CASE WHEN {_is(status, REFUNDED, 's.')} THEN abs({value})" if status and not shop.back else "CASE") + f" WHEN {value} < 0 THEN -{value} END"
        elif back and not {"net", "netto"} & set(words(p["money"].column)):
            value = f"{value} - coalesce({back}, 0)"
        value = once(value) if shop.per_order else value
    elif refunds and value:
        value = f"CASE WHEN {value} < 0 THEN -({value}) END"
    if value:
        shown.append(f"{value} AS sales")
    for what in ("quantity", "cost", "tax"):
        if what in p:
            x = ref(p[what])
            # The tax of a whole order is written like its total: on every line, or on the first.
            if what == "tax" and shop.back_positive or what == "quantity" and shop.back_units:
                x = f"CASE WHEN {_is(shop.back, BACK, 's.')} THEN -abs({x}) ELSE {x} END"
            shown.append(f"{once(x) if what == 'tax' and receipt and (shop.per_order or p[what].column in shop.whole) else x} AS {what}")
    if value and not column and not refunds and shop.has("net"):
        tax = ref(p["tax"]) if shop.with_tax else "0"
        tax = once(tax) if shop.with_tax and receipt and (shop.per_order or p["tax"].column in shop.whole) else tax
        shown.append(f"{value} - coalesce({tax}, 0) AS net")
    shown.append(f"{'concat_ws(chr(31), ' + order + ')' if shop.restarts else receipt or 'row_number() OVER ()'} AS receipt")
    if receipt:
        shown.append(f"{receipt} AS receipt_no")
    for what in ("item", "category", "customer", "staff", "payment", "place", "currency"):
        if what in p:
            shown.append(f"nullif(trim({ref(p[what])}), '') AS {what}")
            linked = p[what].via and model.table(p[what].table).label == p[what].column
            # Two people can share a name, so people from a list are told apart by their key.
            shown.append(f"CAST(s.{_q(p[what].via)} AS VARCHAR) AS {what}_key" if linked else f"{_same(ref(p[what]))} AS {what}_key")
    undone = [_is(c, x, "s.") for c, x in ((shop.back, BACK), (status, REFUNDED)) if c]
    if undone:
        shown.append(f"({' OR '.join(undone)}) AS undone")
    if shop.hour:
        shown.append(f"s.{_q(shop.hour)} AS hour")
    shown.append(f"lower(dayname(s.{_q(shop.date)})) AS weekday_key")
    shown.append(f"CASE WHEN isodow(s.{_q(shop.date)}) > 5 THEN 'Weekend' ELSE 'Monday to Friday' END AS weekpart")
    sql = f"SELECT {', '.join(shown)}\n  FROM {_from(shop)} AS s"
    for (table, via), alias in joins.items():
        key = next(r.to_column for r in model.relationships if (r.table, r.column, r.to_table) == (shop.table, via, table))
        sql += f"\n  LEFT JOIN {_q(table)} AS {alias} ON {alias}.{_q(key)} = s.{_q(via)}"
    gone = _dropped(shop, refunds)
    if gone or shop.until:
        later = [f"coalesce(CAST(s.{_q(shop.date)} AS DATE) > DATE '{shop.until}', false)"] if shop.until else []
        sql += "\n  WHERE NOT (" + " OR ".join(later + [
            _is(c, x, "s.") + (f" AND coalesce(s.{_q(p['money'].column)} < 0, false)" if minus else "") for c, x, minus in gone]) + ")"
    return sql


def _left_out(shop: Shop) -> str:
    """Refunded sales go too, unless refunds are lines or amounts of their own that already bring the total down."""
    return CANCELLED if shop.refunds_offset or "refund" in shop.parts else f"{CANCELLED}|{REFUNDED}"


SOLD = "count(DISTINCT CASE WHEN NOT undone THEN receipt END)"
BASE_FORMULA = FORMULA = {"sales": "sum(sales)", "quantity": "sum(quantity)", "orders": "count(DISTINCT receipt)", "tax": "sum(tax)",
           "basket": "sum(sales) / nullif(count(DISTINCT receipt), 0)", "margin": "sum(sales - quantity * cost)", "net": "sum(net)", "refunds": "sum(sales)",
           "refunded": "count(DISTINCT CASE WHEN sales > 0 THEN receipt END)", "products": "count(DISTINCT item_key)", "pieces": "sum(quantity) / nullif(count(DISTINCT receipt), 0)",
           "customers": "count(DISTINCT customer_key)"}


@dataclass
class Answer:
    reading: str
    columns: list[dict]
    rows: list[list]
    sql: str
    checks: list[dict]
    notes: list[str] = field(default_factory=list)
    total: int = 0
    trend: bool = False


def _col(name, label, kind="number", grain=None):
    return dict(name=name, label=label, kind=kind, role="field", grain=grain)


def _within(p: Period | None) -> str:
    return f"day >= DATE '{p.start}' AND day < DATE '{p.end}'" if p else "true"


EARLY = "Your data starts on"


def say(p: Period | None) -> str:
    if not p:
        return "all dates"
    last = p.end - timedelta(days=1)
    if p.start.year == 1900:
        return f"up to {last.day} {last:%b %Y}"
    if p.start == last:
        return f"{p.start.day} {p.start:%b %Y}"
    if p.start.day == 1 and p.end.day == 1:
        months = (p.end.year - p.start.year) * 12 + p.end.month - p.start.month
        if months == 1:
            return f"{p.start:%B %Y}"
        if months == 12 and p.start.month == 1:
            return str(p.start.year)
    return f"{p.start.day} {p.start:%b %Y} to {last.day} {last:%b %Y}"


def run(con, model: SemanticModel, shop: Shop, r: Report, today: date) -> Answer:
    if r.kind == "listed":
        return _listed(con, model, shop)
    if r.kind == "paydays":
        return _paydays(con, model, shop, r)
    if r.kind in ("unpaid", "settled"):
        return _unpaid(con, model, shop, r, today)
    if r.kind == "left":
        return _left_over(con, model, shop, r, today)
    if r.spending:
        if not shop.expenses:
            raise TallyError("There is no list of expenses in this data. Add one under Your data to ask what you spent.")
        shop = shop.expenses
    asked = {r.by, r.then, *r.where, *r.without}
    if shop.detail and ("item" in asked or "category" in asked and not r.named and "category" not in shop.parts or r.measure in ("products", "quantity", "pieces") and "quantity" not in shop.parts):
        shop = shop.detail
    if r.named:
        far, _, column = r.named.rpartition(".")
        via = next((x.column for x in model.relationships if x.table == shop.table and x.to_table == far), None) if far else ""
        if via is None or not any(c.name == column for c in model.table(far or shop.table).columns):
            raise TallyError("That column isn't in your sales any more.")
        shop = replace(shop, parts={**shop.parts, "category": Part(far or shop.table, column, via)}, labels={**shop.labels, "category": column.replace("_", " ").capitalize()})
    if r.per == "customer" and not shop.has("customer"):
        raise TallyError("Your data doesn't say who bought, so there is no figure per customer. Ask for the average sale instead.")
    if r.kind == "undone":
        return _undone(con, model, shop, r, today)
    if r.kind == "unsent":
        return _unsent(con, model, shop, r, today)
    ahead = r.kind == "ahead" or r.period and r.period.start > today
    shop = replace(shop, until=None if ahead else today, leave=[x for x in shop.leave if not x[1].startswith(NOT_YET)] if ahead else shop.leave)
    if not shop.table:
        raise TallyError("There is no list of sales in this data.")
    others = []
    if shop.currencies and "currency" not in r.where and "currency" not in (r.by, r.then) and r.measure not in ("quantity", "orders", "customers") and r.kind != "quiet":
        main = shop.currencies[0]
        if r.where:  # a customer who pays in pounds is answered in pounds
            every = lines(model, shop)
            told = " AND ".join(f"{k}_key IN ({', '.join(_s(x) for x in _find(con, every, k, v))})" for k, v in r.where.items())
            used = con.execute(f"WITH line AS ({every}) SELECT upper(currency) FROM line WHERE {told} AND currency IS NOT NULL GROUP BY 1 "
                               "ORDER BY count(*) DESC, 1").fetchall()
            main, others = (used[0][0], [c for c, in used[1:]]) if used else (main, [])
        else:
            others = shop.currencies[1:]
        r = r.model_copy(update=dict(where={**r.where, "currency": main}))
    if r.measure == "quantity" and not shop.has("quantity") and r.by == "item":
        r = r.model_copy(update=dict(measure="orders"))
    for need in (r.measure, r.by, r.then, *r.where, *r.without, "hour" if r.hours else None):
        if need and not shop.has(need):
            what = SAY.get(need, need).lower()
            if shop.monthly and need in ("orders", "basket", "weekday", "day", "week", "hour", "weekpart", "pieces"):
                raise TallyError("This data has one line per month, not one per sale, so I can't answer that from it.")
            raise TallyError({
                "margin": "Margin needs your sales, the quantity sold and what each product costs you. Tally didn't find both in this data.",
                "hour": "Your sales don't say what time they happened, so I can't split them by hour."}.get(
                need, f"I couldn't tell which column holds the {what}. You can choose it under Your data."))
    if r.column and not any(c.name == r.column and c.kind is Kind.number for c in model.table(shop.table).columns):
        raise TallyError("That column isn't in your sales any more.")
    # An order's total can't be shared out over its products, so those are valued line by line.
    by_line = shop.per_order and not r.column and (r.measure == "margin" or bool({"item", "category"} & {r.by, r.then, *r.where, *r.without}))
    if by_line and r.named and "receipt" in shop.parts and r.measure != "margin" and not {"item"} & {r.by, r.then, *r.where, *r.without}:
        # A state or a discount code belongs to the whole order, so the order's own total can be used.
        n, r_ = _q(r.named), _q(shop.parts["receipt"].column)
        by_line = "." not in r.named and con.execute(f"SELECT count(*) FROM (SELECT 1 FROM {_from(shop)} AS s WHERE {r_} IS NOT NULL GROUP BY {r_} HAVING count(DISTINCT {n}) > 1)").fetchone()[0] > 0
    unpriced = by_line and not ("price" in shop.parts and "quantity" in shop.parts)
    if unpriced and r.measure == "sales" and shop.has("quantity"):
        r = r.model_copy(update=dict(measure="quantity"))
    if by_line and r.measure == "net" and shop.with_tax:
        raise TallyError("The tax in your data is for the whole order, so I can't take it off product by product. Ask for sales before tax without the products.")
    if by_line and r.measure in ("sales", "basket", "margin", "refunds") and not ("price" in shop.parts and "quantity" in shop.parts):
        raise TallyError(f"'{shop.parts['money'].column.replace('_', ' ')}' is the total of a whole order, and your data has no price per product, so I "
                         "can't say how much each product brought in. Ask for units sold instead.")
    if shop.monthly and r.kind in ("largest", "quiet"):
        raise TallyError("This data has one line per month, not one per sale, so I can't answer that from it.")
    if r.per == "day" and shop.monthly:
        raise TallyError("This data has one line per month, not one per sale, so I can't answer that from it.")
    given = r.measure in ("refunds", "refunded")
    base = lines(model, shop, by_line, given, r.column)
    FORMULA = dict(BASE_FORMULA)
    if shop.line_cost:
        FORMULA["margin"] = "sum(sales - cost)"
    if " AS undone" in base:  # money given back is no sale of its own
        FORMULA = {k: v.replace("count(DISTINCT receipt)", SOLD) for k, v in FORMULA.items()}
    where = [f"{k}_key IN ({', '.join(_s(x) for x in _find(con, base, k, v))})" for k, v in r.where.items()]
    where += [f"coalesce({k}_key, '') NOT IN ({', '.join(_s(x) for x in _find(con, base, k, v))})" for k, v in r.without.items()]
    if r.hours:
        clock = "try_cast(left(CAST(hour AS VARCHAR), 2) AS INTEGER)"
        where.append(f"{clock} >= {r.hours[0]} AND {clock} < {r.hours[1]}")
    first, last, n, raw, left = con.execute(
        f"WITH line AS ({base}) SELECT min(day), max(day), count(*), (SELECT count(*) FROM {_from(shop)} AS s), "
        "count(*) FILTER (WHERE day IS NULL) FROM line").fetchone()
    if not n or first is None:
        raise TallyError("There are no dated sales in this data.")
    notes = [f"Counted in units, because your data gives a price for the whole sale and not for each {'product' if 'item' in asked else 'line'}."] if unpriced and r.measure == "quantity" else []
    if n < raw and not given:
        notes.append(_why_left_out(con, shop, raw - n))
    if others:
        rest = con.execute(f"SELECT currency, sum(sales) FROM ({base}) WHERE currency_key <> {_s(r.where['currency'].lower())} AND {_within(r.period)} "
                           "GROUP BY 1 ORDER BY 1").fetchall() if r.kind != "largest" else []
        notes.append(f"Only {r.where['currency']} is counted, because amounts in different currencies can't be added up."
                     + (f" Also sold: {', '.join(f'{float(v or 0):,.2f} {c.upper()}' for c, v in rest)}." if rest and not set(r.where) - {"currency"} and r.measure == "sales"
                        else f" The data also has {', '.join(others)}."))
    if left:
        notes.append(f"{left:,} line{'s have' if left > 1 else ' has'} no readable date"
                     + (" and so can't be placed in a period." if r.period or r.by in TIME else "."))
    for p in (r.period, r.against):
        if p and p.end > last + timedelta(days=1) and p.start <= today and (p.start > last or last < min(today, p.end) - timedelta(days=1)):
            notes.append(f"Your data stops on {last.day} {last:%B %Y}.")
            break
    if r.against and r.period.start <= today < r.period.end - timedelta(days=1):
        notes.append(f"{say(r.period)} isn't over yet, so this isn't a like-for-like comparison.")
    if r.note:
        notes.append(r.note)
    if r.measure == "tax" and "tax" in shop.parts:
        notes.append(f"Tax here is the column '{shop.parts['tax'].column.replace('_', ' ')}'{', counted once per order' if shop.per_order or shop.parts['tax'].column in shop.whole else ''}.")
    if r.measure == "net":
        notes.append(f"This is '{shop.parts['money'].column.replace('_', ' ')}'" + (f" less '{shop.parts['tax'].column.replace('_', ' ')}'." if shop.with_tax else ", which doesn't include tax."))
    if r.measure in ("sales", "basket", "margin") and r.kind != "quiet" and not r.column:
        if by_line:
            notes.append("Products are valued as quantity × price, before discounts, delivery and anything else added to the whole order.")
        else:
            notes.append(basis(shop))
            if (r.measure == "sales" and r.kind == "figure" and not r.against and not r.per and shop.with_tax and "refund" not in shop.parts and shop.has("tax")
                    and shop.parts["tax"].table == shop.table):
                told = " AND ".join([*where, _within(r.period)])
                a, b = con.execute(f"WITH line AS ({base}) SELECT sum(sales), sum(tax) FROM line WHERE {told}").fetchone()
                if a and b:
                    notes.append(f"Without the tax that is {float(a) - float(b):,.2f}.")
            elif r.measure == "sales" and r.kind == "figure" and not r.against and not r.per and shop.with_tax is False and shop.has("tax") and shop.parts["tax"].table == shop.table:
                told = " AND ".join([*where, _within(r.period)])
                a, b = con.execute(f"WITH line AS ({base}) SELECT sum(sales), sum(tax) FROM line WHERE {told}").fetchone()
                if a and b:
                    notes.append(f"With the tax that is {float(a) + float(b):,.2f}.")
        if "refund" in shop.parts and not by_line and (back := con.execute(
                f"SELECT sum(sales) FROM ({lines(model, shop, refunds=True)}) WHERE {_within(r.period)}").fetchone()[0]):
            net = {"net", "netto"} & set(words(shop.parts["money"].column))
            notes.append(f"{float(back):,.2f} of refunds {'is already' if net else 'is'} taken off.")
    if r.measure == "margin":
        blank, worth = con.execute(f"SELECT count(*), sum(sales) FROM ({base}) WHERE cost IS NULL AND sales IS NOT NULL AND {_within(r.period)}").fetchone()
        if blank:
            notes.append(f"{blank:,} line{'s' if blank > 1 else ''} worth {float(worth or 0):,.2f} {'have' if blank > 1 else 'has'} no cost price "
                         f"and {'are' if blank > 1 else 'is'} not in the margin.")
    if shop.restarts and r.measure in ("orders", "basket"):
        notes.append("Receipt numbers start again on other days, so a sale is a receipt number and its day.")
    kept = _kept(con, model, shop, base, raw)
    span = r.period or Period(start=first, end=last + timedelta(days=1))
    if r.kind == "largest":
        return _largest(con, base, shop, r, " AND ".join([*where, _within(r.period)]), span, notes, kept)
    if r.kind == "quiet":
        return _quiet(con, base, shop, r, today, last, notes, kept)
    f, where_sql = FORMULA[r.measure], " AND ".join([*where, "true"][:max(1, len(where))])
    about = _about(r)
    if r.kind == "new":
        return _new(con, base, shop, where_sql, r, first, span, notes, kept)
    if r.kind == "repeat":
        return _repeat(con, base, shop, r, where_sql, span, notes, kept)
    if r.kind == "names":
        return _names(con, base, shop, r, where_sql, span, notes, kept)
    if r.kind == "days":
        return _open_days(con, base, shop, r, where_sql, about, span, notes, kept)
    if r.kind == "ahead":
        return _ahead(con, base, shop, r, where_sql, about, today, last, notes, kept)
    if r.kind == "seen":
        return _seen(con, base, shop, where_sql, about, notes, kept)
    if r.kind == "together":
        return _together(con, base, r, where_sql, span, notes, kept)
    if r.kind == "used":
        return _used(con, model, shop, r, where_sql, span, notes, kept)
    if r.kind == "ratio":
        return _ratio(con, model, base, shop, r, where_sql, about, span, notes, kept)
    if r.kind == "share":
        return _share(con, base, r, f, where_sql, about, span, notes, kept)
    if r.hours and (dark := con.execute(f"WITH line AS ({base}) SELECT count(*) FROM line WHERE hour IS NULL AND {_within(r.period)}").fetchone()[0]):
        notes.append(f"{dark:,} line{'s' if dark > 1 else ''} without a time {'are' if dark > 1 else 'is'} not counted.")
    if r.measure == "orders" and r.kind == "figure" and "refund" in shop.parts and not r.against:
        told = " AND ".join([*where, _within(r.period)])
        if gone := con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT receipt) - {f} FROM line WHERE {told}").fetchone()[0]:
            notes.append(f"{gone:,} more {'were' if gone > 1 else 'was'} refunded in full and {'are' if gone > 1 else 'is'} not counted.")
    if r.measure == "customers":
        notes.append("Sales without a customer's name aren't counted.")
    if r.kind == "figure" and r.measure == "refunded" and not r.against and not r.per:
        told = " AND ".join([*where, _within(r.period)])
        sql = f"WITH line AS (\n  {base}\n)\nSELECT {f} AS n, coalesce(sum(sales), 0) AS worth\nFROM line\nWHERE {told}"
        n, worth = con.execute(sql).fetchone()
        return Answer(f"Number of refunds{about}, {say(span)}: {n:,}, worth {float(worth):,.2f}", [_col("refunded", "Number of refunds"), _col("refunds", "Refunds")], [[n, worth]], sql, [kept], notes)
    if r.kind == "figure":
        if "receipt" not in shop.parts and r.measure in ("orders", "basket"):
            notes.append("Your data has no receipt number, so each line counts as one sale.")
        name = r.column.replace("_", " ").capitalize() if r.column else shop.labels.get(r.measure, SAY[r.measure])
        if r.against:
            sql = (f"WITH line AS (\n  {base}\n)\nSELECT {f} FILTER (WHERE {_within(r.period)}) AS this_period,\n"
                   f"  {f} FILTER (WHERE {_within(r.against)}) AS other_period\nFROM line\nWHERE {where_sql}")
            sql = _filters(sql, f, r)
            a, b = con.execute(sql).fetchone()
            zero = r.measure not in ("basket",)
            a, b = (float(x) if x is not None else 0.0 if zero else None for x in (a, b))
            change = (a - b) / abs(b) * 100 if a is not None and b else None
            if r.against.start < first - timedelta(days=6):
                change = None
                notes.append(f"{EARLY} {first.day} {first:%B %Y}, so the earlier period isn't complete and the two can't be compared fairly.")
            return Answer(f"{name}{about}: {say(r.period)} against {say(r.against)}",
                          [_col("period", "Period", "text"), _col("value", name)],
                          [[say(r.period), a], [say(r.against), b]], sql, [kept], notes
                          + ([f"That is {'up' if change > 0 else 'down'} {abs(change):.1f}%." if abs(change) >= 0.05 else "That is the same."] if change is not None else []))
        if r.per:
            return _average(con, base, r, f, name, where_sql, about, span, last, today, notes, kept)
        sql = f"WITH line AS (\n  {base}\n)\nSELECT {f} AS {r.measure}\nFROM line\nWHERE {where_sql} AND {_within(r.period)}"
        if r.measure == "margin":
            worth = con.execute(f"WITH line AS ({base}) SELECT sum(sales), {f} FROM line WHERE cost IS NOT NULL AND {where_sql} AND {_within(r.period)}").fetchone()
            if worth[0] and worth[1] is not None:
                notes.insert(0, f"That is {float(worth[1]) / float(worth[0]) * 100:.1f}% of the {float(worth[0]):,.2f} those sales brought in.")
        v = con.execute(sql).fetchone()[0]
        return Answer(f"{name}{about}, {say(span)}", [_col(r.measure, name)], [[0.0 if v is None and r.measure != "basket" else v]],
                      sql, [kept, *_plain_total(con, shop, r, v)], notes)
    if r.then:
        return _grid(con, base, r, where_sql, about, notes, kept, span, FORMULA[r.measure], name=r.column.replace("_", " ").capitalize() if r.column else shop.labels.get(r.measure, SAY[r.measure]), labels=shop.labels)
    return _split(con, base, shop, r, where_sql, about, notes, kept, today, span, FORMULA)


def _about(r: Report) -> str:
    def said(k, v):
        if k == "weekday":
            return {"Weekend": "weekends", "Weekday": "Monday to Friday"}.get(v) or " and ".join(f"{x}s" for x in v.split(MANY))
        if v.startswith("~"):
            return f"{plural('product' if k == 'item' else k)} with '{v[1:]}' in the name"
        return v.replace(MANY, " and ")
    out = "".join(f", {said(k, v)}" for k, v in r.where.items()) + "".join(f", without {said(k, v)}" for k, v in r.without.items())
    if r.hours:
        a, b = r.hours
        out += f", before {b}:00" if a == 0 else f", from {a}:00" if b == 24 else f", {a}:00 to {b}:00"
    return out


def _average(con, base, r: Report, f, name, where, about, span: Period, last: date, today: date, notes, kept) -> Answer:
    """Per day the shop sold something, per week or month of the period, or per customer."""
    days = f" AND weekday_key IN ({', '.join(_s(x) for x in _find(con, base, 'weekday', r.where['weekday']))})" if "weekday" in r.where else ""
    if r.per == "customer":
        n, what = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT customer_key) FROM line WHERE {where} AND {_within(r.period)}").fetchone()[0], "customers who bought"
    elif r.per == "day":
        n, what = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT day) FROM line WHERE {_within(r.period)}{days}").fetchone()[0], "days with sales"
    else:
        lo, hi = con.execute(f"WITH line AS ({base}) SELECT min(day), max(day) FROM line WHERE {_within(r.period)}").fetchone()
        if lo is None:
            raise TallyError("There are no sales in that period.")
        lo = lo.replace(day=1) if lo.day <= 4 else lo
        end = hi + timedelta(days=1)
        if hi < today and (_next(hi.replace(day=1), "month") - end).days <= 3:
            end = _next(hi.replace(day=1), "month")
        if r.per == "week":
            n = (end - lo).days / 7
        else:
            whole = (end.year - lo.year) * 12 + end.month - lo.month
            n = whole + (end.day - 1) / 30.4375 - (lo.day - 1) / 30.4375
        n, what = round(n, 1), f"{r.per}s"
    sql = f"WITH line AS (\n  {base}\n)\nSELECT {f} AS {r.measure}\nFROM line\nWHERE {where} AND {_within(r.period)}"
    v = con.execute(sql).fetchone()[0]
    if not n:
        raise TallyError("There are no sales in that period.")
    notes.insert(0, f"{name} of {float(v or 0):,.2f} over {n:,} {what}.")
    return Answer(f"{name}{about}, average per {r.per}, {say(span)}", [_col("average", f"Average per {r.per}")], [[round(float(v or 0) / float(n), 2)]],
                  sql, [kept], notes)


def _share(con, base, r: Report, f, where, about, span: Period, notes, kept) -> Answer:
    whole = " AND ".join(x for x in where.split(" AND ") if x.startswith("currency_key")) or "true"
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT {f} FILTER (WHERE {where}) AS part,\n  {f} AS whole\nFROM line\nWHERE {whole} AND {_within(r.period)}"
           .replace("sum(sales) / nullif", "sum(sales) / nullif"))
    a, b = (float(x or 0) for x in con.execute(sql).fetchone())
    name = SAY[r.measure]
    return Answer(f"Share of {name.lower()}{about}, {say(span)}", [_col("share", "Share", "percent"), _col("part", name + about), _col("whole", f"All {name.lower()}")],
                  [[round(a / b * 100, 1) if b else None, a, b]], sql, [kept], notes)


def _people(model: SemanticModel, shop: Shop):
    """A list of customers next to the sales."""
    for t in model.tables:
        ws = {singular(w) for w in words(t.name)}
        if t.name != shop.table and t.rows and ws & {"customer", "client", "member", "contact", "patient", "student", "guest"} and not ws & (SALES | INVOICES | OTHER):
            return t
    return None


def _used(con, model, shop: Shop, r: Report, where, span: Period, notes, kept) -> Answer:
    """Orders with a discount code on them, and which codes."""
    base = lines(model, shop).replace("SELECT ", f"SELECT nullif(trim(s.{_q(r.named)}), '') AS code, ", 1)
    cond = f"{where} AND {_within(r.period)}"
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT mode(code) AS code, count(DISTINCT receipt) AS orders, sum(sales) AS sales\nFROM line\n"
           f"WHERE receipt IN (SELECT receipt FROM line WHERE code IS NOT NULL) AND {cond}\nGROUP BY upper(code)\nHAVING mode(code) IS NOT NULL\nORDER BY 2 DESC, 1")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    n, of = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT receipt) FILTER (WHERE code IS NOT NULL), count(DISTINCT receipt) FROM line WHERE {cond}").fetchone()
    what = r.named.replace("_", " ")
    return Answer(f"Orders with a {what}, {say(span)}: {n:,} of {of:,} ({n / of * 100 if of else 0:.1f}%)", [_col("code", what.capitalize(), "text"), _col("orders", "Orders"), _col("sales", "Sales")],
                  rows, sql, [kept], notes, len(rows))


def _listed(con, model: SemanticModel, shop: Shop) -> Answer:
    t = _people(model, shop)
    if not t:
        raise TallyError("There is no list of customers in this data, only the ones named in your sales.")
    key = next((c.name for c in t.columns if re.search(KEYLIKE, c.name) and "phone" not in c.name), None) or t.key
    sql = f"SELECT count(*) AS customers FROM {_q(t.name)}"
    n = con.execute(sql).fetchone()[0]
    different = con.execute(f"SELECT count(DISTINCT {_q(key)}) + count(*) FILTER (WHERE {_q(key)} IS NULL) FROM {_q(t.name)}").fetchone()[0] if key else n
    return Answer(f"Customers on your list '{t.name.replace('_', ' ')}'", [_col("customers", "Customers")], [[n]], sql,
                  [dict(name="Each line counted once", passed=True, detail=f"{n:,} lines in '{t.name}'.")],
                  ["Everyone on the list, whether they bought anything or not."] + ([f"{n - different:,} of them have a number that is on the list twice."] if different < n else []))


def _paydays(con, model, shop: Shop, r: Report) -> Answer:
    """Days between the invoice and the money, for the invoices that were paid."""
    i = shop.invoices
    if not i or not i["paid"] or not i.get("day"):
        raise TallyError("Your data doesn't have both the day an invoice was sent and the day it was paid, so I can't tell how long people take.")
    who: Part | None = i["who"]
    day, paid = (f"CAST(i.{_q(i[k])} AS DATE)" for k in ("day", "paid"))
    name = f"i.{_q(who.column)}" if who and who.table == i["table"] else None
    test = f"{paid} IS NOT NULL AND {day} IS NOT NULL"
    if "customer" in r.where and name:
        test += f" AND {_same(name)} = {_same(_s(r.where['customer']))}"
    if r.period:
        test += f" AND {_within(r.period).replace('day ', day + ' ')}"
    late = f", count(*) FILTER (WHERE {paid} > CAST(i.{_q(i['due'])} AS DATE)) AS late" if i["due"] else ""
    pick = f"mode(trim({name})) AS customer, " if r.by else ""
    sql = (f"SELECT {pick}avg(date_diff('day', {day}, {paid})) AS days, count(*) AS invoices{late}\nFROM {_q(i['table'])} AS i\nWHERE {test}"
           + (f"\nGROUP BY {_same(name)}\nORDER BY 2 {'ASC' if r.lowest else 'DESC'}, 1" if r.by else ""))
    if r.by and not name:
        raise TallyError("These invoices don't name the customer in the same list, so I can't tell who pays late.")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    at = 1 if r.by else 0
    for x in rows:
        x[at] = round(x[at], 1) if x[at] is not None else None
    n = con.execute(f"SELECT count(*) FROM {_q(i['table'])} AS i WHERE {test}").fetchone()[0]
    waiting = con.execute(f"SELECT count(*) FROM {_q(i['table'])} AS i WHERE {paid} IS NULL").fetchone()[0]
    reading = ("Slowest payers: days from invoice to payment" if r.by and not r.lowest else "Days from invoice to payment") + _about(r) + (f", {say(r.period)}" if r.period else "")
    return Answer(reading, [*([_col("customer", "Customer", "text")] if r.by else []), _col("days", "Average days to pay"), _col("invoices", "Invoices"), *([_col("late", "Paid late")] if late else [])],
                  rows, sql, [dict(name="Every paid invoice counted once", passed=n == sum(x[at + 1] for x in rows), detail=f"{n:,} invoices with both days.")],
                  [f"From '{i['day'].replace('_', ' ')}' to '{i['paid'].replace('_', ' ')}'.", *([f"{waiting:,} not paid yet are not in the average."] if waiting else [])], len(rows))


def _ratio(con, model, base, shop: Shop, r: Report, where, about, span: Period, notes, kept) -> Answer:
    """Fees, tips or refunds against the sales they belong to."""
    other = lines(model, shop, column=r.column) if r.column else lines(model, shop, refunds=True)
    what = r.column.replace("_", " ") if r.column else "refunds"
    base = lines(model, shop)
    cond = f"{where} AND {_within(r.period)}"
    sql = (f"WITH line AS (\n  {base}\n), other AS (\n  {other}\n)\nSELECT (SELECT sum(sales) FROM line WHERE {cond}) AS sales,\n"
           f"  (SELECT sum(sales) FROM other WHERE {cond}) AS amount,\n  (SELECT count(DISTINCT receipt) FROM other WHERE sales <> 0 AND {cond}) AS n")
    a, b, n = con.execute(sql).fetchone()
    a, b = float(a or 0), abs(float(b or 0))
    basis_ = [basis(shop)]
    if r.how == "average":
        return Answer(f"Average {what}{about}, {say(span)}", [_col("average", f"Average {what}"), _col("n", f"Sales with {what}")], [[b / n if n else None, n]], sql, [kept],
                      [f"Only sales that had some {what} are in the average.", *[x for x in notes if x not in basis_]])
    if r.how == "after":
        return Answer(f"Sales after {what}{about}, {say(span)}", [_col("what", "", "text"), _col("value", "Amount")],
                      [[f"Left after {what}", a - b], ["Sales", a], [what.capitalize(), -b]], sql, [kept], notes, 3)
    whole = a if r.column else a + b
    return Answer(f"{what.capitalize()} as a share of sales{about}, {say(span)}", [_col("share", "Share", "percent"), _col("part", what.capitalize()), _col("whole", "Sales" if r.column else "Sales before refunds")],
                  [[round(b / whole * 100, 1) if whole else None, b, whole]], sql, [kept], notes)


def _new(con, base, shop: Shop, where, r: Report, first: date, span: Period, notes, kept) -> Answer:
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT mode(customer) AS customer, min(day) AS first_sale, count(DISTINCT receipt) AS orders\nFROM line\n"
           f"WHERE customer_key IS NOT NULL AND {where}\nGROUP BY customer_key\nHAVING min(day) >= DATE '{span.start}' AND min(day) < DATE '{span.end}'\nORDER BY 2 DESC, 1")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    notes = [n for n in notes if not n.startswith("Sales here")]
    notes.append(f"New means their first sale in this data, which starts on {first.day} {first:%B %Y}." + (
        " Everybody looks new at the start of it." if (span.start - first).days < 60 else ""))
    return Answer(f"New customers, {say(span)}: {len(rows):,}", [_col("customer", "Customer", "text"), _col("first_sale", "First sale", "date", "day"), _col("orders", "Sales so far")],
                  rows[:2000], sql, [kept], notes, len(rows))


def _seen(con, base, shop: Shop, where, about, notes, kept) -> Answer:
    worth = ", sum(sales) AS sales" if shop.has("sales") and not shop.currencies else ""
    sql = f"WITH line AS (\n  {base}\n)\nSELECT max(day) AS last_sale, min(day) AS first_sale, count(DISTINCT receipt) AS orders{worth}\nFROM line\nWHERE {where}"
    row = list(con.execute(sql).fetchone())
    return Answer(f"Last sale{about}", [_col("last_sale", "Last sale", "date", "day"), _col("first_sale", "First sale", "date", "day"), _col("orders", "Sales so far"),
                  *([_col("sales", "Total so far")] if worth else [])], [row], sql, [kept], notes if worth else [n for n in notes if not n.startswith("Sales here")])


def _money_notes(notes, worth):
    return notes if worth else [n for n in notes if not n.startswith("Sales here")]


def _repeat(con, base, shop: Shop, r: Report, where, span, notes, kept) -> Answer:
    """Customers who came back, or who spent more than a figure."""
    worth = shop.has("sales")
    test = f"sum(sales) > {float(r.over)}" if r.over is not None else "count(DISTINCT receipt) = 1" if r.lowest else "count(DISTINCT receipt) > 1"
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT mode(customer) AS customer, count(DISTINCT receipt) AS orders{', sum(sales) AS sales' if worth else ''}\nFROM line\n"
           f"WHERE customer_key IS NOT NULL AND {where} AND {_within(r.period)}\nGROUP BY customer_key\nHAVING {test}\nORDER BY {'3 DESC' if r.over is not None else '2 DESC'}, 1")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    n = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT customer_key) FROM line WHERE {where} AND {_within(r.period)}").fetchone()[0]
    what = f"Customers who spent more than {r.over:,.2f}" if r.over is not None else "Customers who bought only once" if r.lowest else "Customers who bought more than once"
    return Answer(f"{what}, {say(span)}: {len(rows):,} of {n:,}", [_col("customer", "Customer", "text"), _col("orders", "Number of sales"), *([_col("sales", "Sales")] if worth else [])],
                  rows[:2000], sql, [kept], _money_notes(notes, worth), len(rows))


def _names(con, base, shop: Shop, r: Report, where, span, notes, kept) -> Answer:
    """Everything that was sold, or everyone who bought, in alphabetical order."""
    by = r.by or "item"
    worth = shop.has("sales") and not (shop.per_order and by in ("item", "category")) and not shop.currencies
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT mode({by}) AS {by}, count(DISTINCT receipt) AS orders{', sum(sales) AS sales' if worth else ''}, max(day) AS last_sale\nFROM line\n"
           f"WHERE {by}_key IS NOT NULL AND {where} AND {_within(r.period)}\nGROUP BY {by}_key\nORDER BY 1")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    head = shop.labels.get(by) or HEADS.get(by, by.capitalize())
    return Answer(f"{plural(head.lower()).capitalize()} in your sales, {say(span)}: {len(rows):,}", [_col(by, head, "text"), _col("orders", "Number of sales"),
                  *([_col("sales", "Sales")] if worth else []), _col("last_sale", "Last sale", "date", "day")], rows[:2000], sql, [kept], _money_notes(notes, worth), len(rows))


def _open_days(con, base, shop: Shop, r: Report, where, about, span, notes, kept) -> Answer:
    test = f"\nHAVING sum(sales) > {float(r.over)}" if r.over is not None else ""
    sql = f"WITH line AS (\n  {base}\n)\nSELECT day, sum(sales) AS sales\nFROM line\nWHERE day IS NOT NULL AND {where} AND {_within(r.period)}\nGROUP BY day{test}\nORDER BY day"
    rows = [list(x) for x in con.execute(sql).fetchall()]
    return Answer(f"Days with sales{f' over {r.over:,.2f}' if r.over is not None else ''}{about}, {say(span)}: {len(rows):,}",
                  [_col("day", "Day", "date", "day"), _col("sales", "Sales")], rows[:2000], sql, [kept], notes, len(rows))


def _ahead(con, base, shop: Shop, r: Report, where, about, today, last, notes, kept) -> Answer:
    """What is in the diary."""
    p = r.period or Period(start=today + timedelta(days=1), end=max(last, today) + timedelta(days=2))
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT day, count(DISTINCT receipt) AS bookings, sum(sales) AS sales\nFROM line\nWHERE day > DATE '{today}' AND {where} AND {_within(p)}\n"
           "GROUP BY day\nORDER BY day")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    n, worth = sum(x[1] for x in rows), float(sum(x[2] or 0 for x in rows))
    notes = [x for x in notes if not x.startswith("Your data stops")] + ["These are already in your data with a date still to come. It isn't a forecast."]
    return Answer(f"Booked ahead{about}, {say(p)}: {n:,}, worth {worth:,.2f}", [_col("day", "Day", "date", "day"), _col("bookings", "Bookings"), _col("sales", "Worth")],
                  rows, sql, [kept], notes, len(rows))


STATUSES = {"cancelled": r"cancel.*|void.*|annul.*|storn.*", "no-show": r"no.?show.*|did not attend|dna|absent", "failed": r"fail.*|declin.*|denied|blocked|incomplete",
            "pending": NOT_YET}


def _undone(con, model, shop: Shop, r: Report, today) -> Answer:
    """How many were cancelled, didn't turn up or failed, and what they would have brought in."""
    where = [p.column for k in ("status", "type", "void") if (p := shop.parts.get(k)) and p.table == shop.table]
    if not where:
        raise TallyError("Your data doesn't say which sales were cancelled or failed.")
    every = replace(shop, leave=[], back=None, until=None, parts={k: v for k, v in shop.parts.items() if k not in ("status", "refund")})
    base = lines(model, every)
    pattern = "|".join(STATUSES[x] for x in r.status)
    test = " OR ".join(_is(c, YES if c == getattr(shop.parts.get("void"), "column", None) and "cancelled" in r.status else pattern, "s.") for c in where)
    said = f"lower(trim(s.{_q(where[0])}))"
    base = base.replace("SELECT ", f"SELECT {said} AS said, ({test}) AS hit, ", 1)
    names = [f"{k}_key IN ({', '.join(_s(x) for x in _find(con, base, k, v))})" for k, v in r.where.items()]
    cond = " AND ".join(["hit", *names, _within(r.period)])
    key, shown = (f"{r.by}_key", f"mode({r.by})") if r.by else ("said", "said")
    sql = f"WITH line AS (\n  {base}\n)\nSELECT {shown} AS said, count(DISTINCT receipt) AS n, sum(sales) AS sales\nFROM line\nWHERE {cond}\nGROUP BY {key}\nORDER BY 2 DESC, 1"
    rows = [list(x) for x in con.execute(sql).fetchall()]
    n, raw = con.execute(f"WITH line AS ({base}) SELECT count(*), (SELECT count(*) FROM {_from(shop)} AS s) FROM line").fetchone()
    first = con.execute(f"WITH line AS ({base}) SELECT min(day), max(day) FROM line").fetchone()
    span = r.period or Period(start=first[0], end=first[1] + timedelta(days=1))
    total = sum(x[1] for x in rows)
    of = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT receipt) FROM line WHERE {' AND '.join([*names, _within(r.period)])}").fetchone()[0]
    label = " and ".join({"cancelled": "cancelled", "no-show": "no-shows", "failed": "failed or declined", "pending": "not finished"}[x] for x in r.status)
    return Answer(f"{label.capitalize()}{_about(r)}, {say(span)}: {total:,} of {of:,} ({total / of * 100 if of else 0:.1f}%), worth {float(sum(x[2] or 0 for x in rows)):,.2f}",
                  [_col("said", HEADS.get(r.by, r.by.capitalize()) if r.by else "What your data says", "text"), _col("n", "Number"), _col("sales", "Worth")], rows, sql,
                  [dict(name="Every line read once", passed=n == raw, detail=f"{raw:,} lines in '{shop.table}', {n:,} looked at.")], ["These are not in your sales figures."], len(rows))


def _unsent(con, model, shop: Shop, r: Report, today) -> Answer:
    """Orders that still have to go out."""
    t = model.table(shop.table)
    status = next((c.name for c in t.columns if c.kind is Kind.text and re.fullmatch(r"(fulfil?lment|shipping|delivery|shipment|dispatch)( status)?", " ".join(words(c.name)))), None)
    sent = next((c.name for c in t.columns if re.fullmatch(r"(date |order )?(shipped|sent|dispatched|fulfil?led)( (at|on|date))?|ship(ping|ped)? date", " ".join(words(c.name)))), None)
    if not status and not sent:
        raise TallyError("Your data doesn't say which orders were sent, so I can't tell.")
    base = lines(model, replace(shop, until=None))
    test = (f"NOT {_is(status, 'fulfil?led|shipped|sent|delivered|complete.*|dispatched|in.?transit|out for delivery|picked.?up|restocked|yes', 's.')}" if status else f"s.{_q(sent)} IS NULL")
    base = base.replace("SELECT ", f"SELECT ({test}) AS waiting, ", 1)
    who = "mode(customer) AS customer, " if shop.has("customer") else ""
    cond = f"waiting AND sales IS NOT NULL{' AND NOT undone' if ' AS undone' in base else ''} AND {_within(r.period)}" if shop.per_order else (
        f"waiting{' AND NOT undone' if ' AS undone' in base else ''} AND {_within(r.period)}")
    number = "any_value(receipt_no)" if "receipt" in shop.parts else "NULL"
    sql = f"WITH line AS (\n  {base}\n)\nSELECT {number} AS receipt, min(day) AS day, {who}sum(sales) AS sales\nFROM line\nWHERE {cond}\nGROUP BY line.receipt\nORDER BY 2, 1"
    rows = [list(x) for x in con.execute(sql).fetchall()]
    column = (status or sent).replace("_", " ")
    return Answer(f"Orders not sent yet: {len(rows):,}", [_col("receipt", "Order", "text"), _col("day", "Date", "date", "day"), *([_col("customer", "Customer", "text")] if who else []), _col("sales", "Total")],
                  rows[:2000], sql, [dict(name="Every order listed once", passed=True, detail=f"Judged by the column '{column}'. Cancelled and refunded orders are not listed.")],
                  [f"Judged by the column '{column}'. Cancelled and refunded orders are not in the list."], len(rows))


def _left_over(con, model, shop: Shop, r: Report, today) -> Answer:
    """Sales less the list of expenses, over the days both cover."""
    if not shop.expenses:
        raise TallyError("There is no list of expenses in this data. Add one under Your data to see what is left after them.")
    before = bool(shop.with_tax) and shop.has("net")  # the tax is collected for the state, so it isn't earned
    a = run(con, model, shop, Report(period=r.period, measure="net" if before else "sales"), today)
    b = run(con, model, shop, Report(period=r.period, spending=True), today)
    x, y = float(a.rows[0][0] or 0), float(b.rows[0][0] or 0)
    when = say(r.period) if r.period else a.reading.split(", ", 1)[1]
    return Answer(f"Sales less expenses, {when}", [_col("what", "", "text"), _col("value", "Amount")], [["Left after expenses", x - y], ["Sales before tax" if before else "Sales", x], ["Expenses", -y]],
                  f"{a.sql};\n\n{b.sql}", [*a.checks, *b.checks], [*a.notes, *b.notes, "Only expenses in your list are taken off, so this isn't your profit for tax."], 3)


def _together(con, base, r: Report, where, span: Period, notes, kept) -> Answer:
    if "item" not in r.where:
        sql = (f"WITH line AS (\n  {base}\n), pair AS (\n  SELECT DISTINCT receipt, item_key, item FROM line WHERE item_key IS NOT NULL AND {where} AND {_within(r.period)}\n)\n"
               "SELECT mode(a.item) AS item, mode(b.item) AS other, count(DISTINCT a.receipt) AS orders\nFROM pair a JOIN pair b ON a.receipt = b.receipt AND a.item_key < b.item_key\n"
               "GROUP BY a.item_key, b.item_key\nORDER BY 3 DESC, 1, 2")
        rows = [list(x) for x in con.execute(sql).fetchall()]
        notes = [x for x in notes if not x.startswith(("Sales here", "Products are valued"))]
        return Answer(f"Products bought together most often, {say(span)}", [_col("item", "Product", "text"), _col("other", "With", "text"), _col("orders", "Sales with both")],
                      rows[:r.limit or 10], sql, [kept], notes, min(len(rows), r.limit or 10))
    sql = (f"WITH line AS (\n  {base}\n), basket AS (\n  SELECT DISTINCT receipt FROM line WHERE {where} AND {_within(r.period)}\n)\n"
           f"SELECT mode(item) AS item, count(DISTINCT receipt) AS orders,\n  round(100.0 * count(DISTINCT receipt) / (SELECT count(*) FROM basket), 1) AS share\n"
           f"FROM line\nWHERE receipt IN (SELECT receipt FROM basket) AND NOT ({where}) AND item_key IS NOT NULL\nGROUP BY item_key\nORDER BY 2 DESC, 1")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    n = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT receipt) FROM line WHERE {where} AND {_within(r.period)}").fetchone()[0]
    notes = [x for x in notes if not x.startswith(("Sales here", "Products are valued"))]
    notes.append(f"Out of {n:,} sales with {_about(r)[2:]}.")
    return Answer(f"Bought together with {_about(r)[2:]}, {say(span)}", [_col("item", "Product", "text"), _col("orders", "Sales with both"), _col("share", "Of those sales", "percent")],
                  rows[:r.limit or 10], sql, [kept], notes, min(len(rows), r.limit or 10))


def _why_left_out(con, shop: Shop, n: int) -> str:
    """ "24 lines are left out: 13 'cancelled', 6 'pending'." """
    seen: dict[str, int] = {}
    for c, x, minus in _dropped(shop):
        for v, k in con.execute(f"SELECT lower(trim({_q(c)})), COUNT(*) FROM {_from(shop)} AS s WHERE {_is(c, x)}"
                                + (f" AND {_q(shop.parts['money'].column)} < 0" if minus else "") + " GROUP BY 1").fetchall():
            v = v if not re.fullmatch(YES, v) or len(v) > 4 else c.replace("_", " ")
            seen[v] = max(k, seen.get(v, 0))
    said = ", ".join(f"{k:,} '{v}'" for v, k in sorted(seen.items(), key=lambda x: -x[1])[:6])
    if shop.until:
        later = con.execute(f"SELECT count(*) FROM {_from(shop)} AS s WHERE CAST({_q(shop.date)} AS DATE) > DATE '{shop.until}'"
                            + "".join(f" AND NOT {_is(c, x)}" for c, x, minus in _dropped(shop) if not minus)).fetchone()[0]
        if later:
            said = f"{said}{', ' if said else ''}{later:,} dated after today"
    return f"{n:,} line{'s are' if n > 1 else ' is'} left out, because {'they are' if n > 1 else 'it is'} not a finished sale: {said}."


def _filters(sql: str, f: str, r: Report) -> str:
    """FILTER belongs to each aggregate, so a formula with two of them needs it twice."""
    for p in (r.period, r.against):
        cond = f"FILTER (WHERE {_within(p)})"
        count = SOLD if SOLD in f else "count(DISTINCT receipt)"
        parts = {"basket": f"sum(sales) {cond} / nullif({count} {cond}, 0)"}.get(r.measure)
        if parts:
            sql = sql.replace(f"{f} {cond}", parts)
    return sql


HEADS = {"weekpart": "Part of the week", "weekday": "Day of the week", "hour": "Hour of the day", "payment": "Payment type", "item": "Product", "staff": "Staff member"}


def _grid(con, base, r: Report, where, about, notes, kept, span, f, name, labels) -> Answer:
    """Two splits at once: each month, and within it each product."""
    def part(by):
        if by in TIME:
            return f"CAST(date_trunc('{by}', day) AS DATE)", f"any_value(CAST(date_trunc('{by}', day) AS DATE))", _col(by, by.capitalize(), "date", "day" if by == "week" else by)
        if by == "weekday":
            return "isodow(day)", "any_value(dayname(day))", _col(by, HEADS[by], "text")
        head = labels.get(by) or HEADS.get(by, by.capitalize())
        return (by if by in ("hour", "weekpart") else f"{by}_key"), f"mode({by})", _col(by, head, "text")
    (k1, s1, c1), (k2, s2, c2) = part(r.by), part(r.then)
    timed = (*TIME, "weekday", "hour", "weekpart")
    first = "k1" if r.by in timed else "sum(v) OVER (PARTITION BY k1) DESC NULLS LAST, k1"
    second = "k2" if r.then in timed else "v DESC NULLS LAST, k2"
    sql = (f"WITH line AS (\n  {base}\n), part AS (\n  SELECT {k1} AS k1, {k2} AS k2, {s1} AS a, {s2} AS b, {f} AS v\n  FROM line\n  WHERE {where} AND {_within(r.period)}\n"
           f"  GROUP BY 1, 2\n)\nSELECT a AS \"{r.by}\", b AS \"{r.then}\", v AS {r.measure}\nFROM part\nORDER BY {first}, {second}")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    checks = [kept]
    if r.measure in ("sales", "quantity", "tax", "margin", "refunds", "net"):
        whole = con.execute(f"WITH line AS ({base}) SELECT {f} FROM line WHERE {where} AND {_within(r.period)}").fetchone()[0]
        good = abs(float(whole or 0) - float(sum(x[2] for x in rows if x[2] is not None))) < 0.005 * max(1, len(rows))
        checks.append(dict(name="The parts add up", passed=good, detail=f"All {len(rows):,} lines together come to {float(whole or 0):,.2f}, "
                           "the same as the total worked out on its own." if good else "The parts don't add up to the total."))
    return Answer(f"{name} by {c1['label'].lower()} and {c2['label'].lower()}{about}, {say(span)}", [c1, c2, _col(r.measure, name)], rows[:2000], sql, checks, notes, len(rows))


def _split(con, base, shop, r: Report, where, about, notes, kept, today, span, formula) -> Answer:
    if r.per == "day":  # an average Monday, not all Mondays together
        formula = {**formula, r.measure: f"{formula[r.measure]} / nullif(count(DISTINCT day), 0)"}
    f, name, by = formula[r.measure], r.column.replace("_", " ").capitalize() if r.column else shop.labels.get(r.measure, SAY[r.measure]), r.by
    if by in TIME:
        key, shown, order = f"date_trunc('{by}', day)", f"CAST(date_trunc('{by}', day) AS DATE)", "1"
        need = "day IS NOT NULL"
        kind, grain = "date", "day" if by == "week" else by
    elif by == "weekday":
        key = shown = "isodow(day)"
        order, need, kind, grain = "1", "day IS NOT NULL", "text", None
    elif by == "weekpart":
        key = shown = "weekpart"
        order, need, kind, grain = "1", "day IS NOT NULL", "text", None
    elif by == "hour":
        key = shown = "hour"
        order, need, kind, grain = "1", "hour IS NOT NULL", "text", None
    else:
        key, shown, order, need, kind, grain = f"{by}_key", f"mode({by})", "2", "true", "text", None
    ranked = r.limit or r.lowest
    if by not in TIME and by not in ("weekday", "hour", "weekpart") or ranked:
        order = f"2 {'ASC' if r.lowest else 'DESC'} NULLS LAST, 1"
    # Money goes with units, and units with money: "best" by one is often not best by the other.
    extra = {"sales": "quantity", "quantity": "sales"}.get(r.measure) if by in ("item", "category") else (
        "orders" if by == "customer" and r.measure == "sales" else None)
    if extra == "sales" and shop.currencies and "currency" not in r.where:
        extra = None
    if extra and f" AS {extra}" not in base and extra != "orders":
        extra = None
    if r.measure == "margin":
        extra = "sales"
    if r.per:
        name, extra = f"{name}, average per day", None
    if by == "weekpart" and not r.per:
        notes.append("A weekend has two days, Monday to Friday has five.")
    if r.column:
        extra = None
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT {shown} AS {by},\n  {f} AS {r.measure}" + (
        f",\n  {formula[extra]} AS {extra}" if extra else "") +
        f"\nFROM line\nWHERE {where} AND {_within(r.period)} AND {need}\nGROUP BY {key}\nORDER BY {order}")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    checks = [kept]
    if r.measure in ("sales", "quantity", "tax", "margin", "refunds", "net") and not r.per:
        whole = con.execute(f"WITH line AS ({base}) SELECT {f} FROM line WHERE {where} AND {_within(r.period)} AND {need}").fetchone()[0]
        parts = sum(x[1] for x in rows if x[1] is not None)
        good = abs(float(whole or 0) - float(parts)) < 0.005 * max(1, len(rows))
        checks.append(dict(name="The parts add up", passed=good, detail=f"All {len(rows):,} lines together come to {float(whole or 0):,.2f}, "
                           "the same as the total worked out on its own." if good else "The parts don't add up to the total."))
    if by not in TIME and by not in ("weekday", "hour", "weekpart"):
        blank = [x for x in rows if x[0] is None]
        if blank:
            v = blank[0][1]
            notes.append(f"{name}{f' of {float(v):,.2f}' if v is not None else ''} {'have' if r.measure != 'basket' else 'has'} no {by} "
                         "in the data" + (", so they aren't ranked." if ranked else "."))
            rows = [x for x in rows if x[0] is not None] + ([] if ranked else blank)
    if by == "weekday":
        for x in rows:
            x[0] = WEEKDAYS[x[0] - 1]
    elif by in TIME and rows and not ranked:
        rows = _gaps(rows, by, r.measure)
    if "receipt" not in shop.parts and r.measure in ("orders", "basket"):
        notes.append("Your data has no receipt number, so each line counts as one sale.")
    total = len(rows)
    cut = rows[:r.limit] if r.limit else rows[:2000]
    if r.limit and len(rows) > r.limit and rows[r.limit][1] == cut[-1][1]:
        notes.append(f"Others share the last place, with {float(cut[-1][1]):,.2f}.")
    if by in TIME and not ranked and rows and r.period is None and today >= rows[-1][0]:
        end = _next(rows[-1][0], by)
        if end > today:
            notes.append(f"The last {by} isn't over yet.")
    head = {"weekpart": "Part of the week", "weekday": "Day of the week", "hour": "Hour of the day", "place": "Place", "payment": "Payment type", "currency": "Currency", "item": "Product", "staff": "Staff member"}.get(by, by.capitalize())
    head = shop.labels.get(by, head)
    if by in ("weekday", "hour") and ranked:
        r = r.model_copy(update=dict(limit=None))
        name, about = f"{name}", f", {'quietest' if r.lowest else 'busiest'} first{about}"
    things = plural({"item": "product", "payment": "payment type"}.get(by, head.lower()))
    which = f"{'Lowest' if r.lowest else 'Top'} {r.limit} {things} by {name.lower()}" if r.limit else name
    if r.limit and total <= r.limit and by not in TIME:
        which = f"{things.capitalize()} by {name.lower()}, {'lowest' if r.lowest else 'highest'} first"
    reading = f"{which}{'' if r.limit else ' by ' + head.lower()}{about}, {say(span)}"
    return Answer(reading, [_col(by, head, kind, grain), _col(r.measure, name), *([_col(extra, SAY[extra])] if extra else [])],
                  cut, sql, checks, notes, total)


def _next(d: date, by: str) -> date:
    if by in ("day", "week"):
        return d + timedelta(days=1 if by == "day" else 7)
    i = d.year * 12 + d.month - 1 + {"month": 1, "quarter": 3, "year": 12}[by]
    return date(i // 12, i % 12 + 1, 1)


def _gaps(rows, by, measure):
    """A month with no sales is a zero on the chart, not a missing month."""
    have = {x[0]: x for x in rows}
    at, end, out = min(have), max(have), []
    while at <= end and len(out) < 5000:
        out.append(have.get(at) or [at, None if measure == "basket" else 0, *[0] * (len(rows[0]) - 2)])
        at = _next(at, by)
    return out


def _find(con, base, what: str, said: str) -> list[str]:
    """The keys behind a name a person typed. Never guesses between two."""
    if what == "weekday" and MANY not in said:
        days = [d.lower() for d in WEEKDAYS]
        return {"Weekend": days[5:], "Weekday": days[:5]}.get(said) or [said.lower()]
    if MANY in said:
        return [x for one in said.split(MANY) for x in _find(con, base, what, one)]
    if said.startswith("~"):
        test = " AND ".join(f"regexp_matches(strip_accents(lower({what})), {_s(_wordy(w))})" for w in said[1:].split())
        rows = con.execute(f"WITH line AS ({base}) SELECT DISTINCT {what}_key FROM line WHERE {test}").fetchall()
        if not rows:
            raise TallyError(f"No {what} in your sales has '{said[1:]}' in its name.")
        return [str(x) for x, in rows]
    rows = con.execute(f"WITH line AS ({base}) SELECT DISTINCT {what}_key, {what} FROM line WHERE {_same(what)} = {_same(_s(said))}").fetchall()
    if not rows:
        raise TallyError(f"There is no {what} called '{said}' in your sales.")
    return [str(x[0]) for x in rows]


def _wordy(w: str) -> str:
    return rf"\b{re.escape(singular(w))}(e?s)?\b"


def _kept(con, model, shop: Shop, base: str, raw: int) -> dict:
    """Looking up names must neither repeat a sale line nor lose one."""
    n = con.execute(f"SELECT count(*) FROM ({re.sub(r'\n  WHERE NOT .*$', '', base, flags=re.S)})").fetchone()[0]
    return dict(name="Every sale line counted once", passed=n == raw,
                detail=f"{raw:,} lines in your file, {n:,} after looking up names." if n != raw or " JOIN " in base
                else f"All {raw:,} lines in '{shop.table}' were read once.")


def _plain_total(con, shop: Shop, r: Report, v) -> list[dict]:
    """The same figure from the untouched table, added up in Python instead of SQL. Nothing is claimed where that isn't done."""
    p = shop.parts.get({"sales": "money", "quantity": "quantity"}.get(r.measure, ""))
    column = r.column or p and p.table == shop.table and p.column
    if not column or set(r.where) - {"currency"} or r.without or r.hours or r.measure not in ("sales", "quantity"):
        return []
    receipt, back, money, coin = (shop.parts.get(k) for k in ("receipt", "refund", "money", "currency"))
    back = back if r.measure == "sales" and not r.column and not {"net", "netto"} & set(words(column)) else None
    once = receipt and (shop.per_order and r.measure == "sales" or r.column in shop.whole)
    gone = _dropped(shop)
    want = r.where.get("currency", "").lower()
    cols = ", ".join([_q(column), f"CAST({_q(shop.date)} AS DATE)", _q(receipt.column) if once else "NULL", _q(back.column) if back else "NULL",
                      _q(money.column) if money and money.table == shop.table else "NULL", _q(coin.column) if want else "NULL",
                      _q(shop.back) if shop.back else "NULL", *(_q(c) for c, _, _ in gone)])
    total, seen, cur = 0, set(), con.execute(f"SELECT {cols} FROM {_from(shop)} AS s")
    while part := cur.fetchmany(50000):
        for x, day, number, refund, amount, code, kind, *said in part:
            if x is None or shop.until and day and day > shop.until or want and (code or "").strip().lower() != want:
                continue
            if any(v and re.fullmatch(p, str(v).strip().lower()) and (not minus or (amount or 0) < 0) for v, (_, p, minus) in zip(said, gone)):
                continue
            if once and number is not None:
                mark = (number, day) if shop.restarts else number
                if mark in seen:
                    continue
                seen.add(mark)
            if kind and not r.column and (r.measure == "sales" or shop.back_units) and re.fullmatch(BACK, kind.strip().lower()):
                x = -abs(x)
            if r.period is None or day and r.period.start <= day < r.period.end:
                total += x - abs(refund or 0)
    good = abs(float(total) - float(v or 0)) < 0.01
    return [dict(name="Added up a second way", passed=good, detail=f"Going through '{column.replace('_', ' ')}' line by line outside the database gives "
                 f"{float(total):,.2f} {'too' if good else 'instead'}.")]


def _largest(con, base, shop: Shop, r: Report, where: str, span: Period, notes, kept) -> Answer:
    """Whole sales, not single lines: a receipt with ten small lines can be the biggest."""
    who = [k for k in ("customer", "staff") if shop.has(k)]
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT " + ("any_value(receipt_no) AS receipt, " if "receipt" in shop.parts else "") + "min(day) AS day, "
           + "".join(f"mode({k}) AS {k}, " for k in who) + f"sum(sales) AS sales\nFROM line\nWHERE {where}\nGROUP BY line.receipt"
           + ("" if "receipt" in shop.parts else ", day") + f"\nORDER BY sales {'ASC' if r.lowest else 'DESC'} NULLS LAST, day DESC")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    if r.over is not None:
        rows = [x for x in rows if float(x[-1] or 0) > r.over]
    n = r.limit or 10
    if len(rows) > n and rows[n][-1] == rows[n - 1][-1]:
        notes.append(f"Others share the last place, with {float(rows[n - 1][-1]):,.2f}.")
    cols = [*([_col("receipt", "Receipt", "text")] if "receipt" in shop.parts else []), _col("day", "Date", "date", "day"),
            *(_col(k, {"customer": "Customer", "staff": "Staff member"}[k], "text") for k in who), _col("sales", "Total")]
    over = f"{len(rows):,} {'expenses' if 'sales' in shop.labels else 'sales'} over {r.over:,.2f}, {say(span)}" if r.over is not None else ""
    return Answer(over or f"{'Smallest' if r.lowest else 'Largest'} {'expenses' if 'sales' in shop.labels else 'sales'}, {say(span)}", cols, rows[:n], sql, [kept], notes, len(rows))


def _quiet(con, base, shop, r: Report, today, last, notes, kept) -> Answer:
    if r.by == "item":
        return _still(con, base, shop, r, today, last, notes, kept)
    if not shop.has("customer"):
        raise TallyError("Your sales don't say which customer bought, so I can't tell who has gone quiet.")
    end = min(today, last)  # judged by the newest sale in the data, or everybody looks quiet when the export is old
    since = r.period.start if r.period else end - timedelta(days=r.days)
    worth = shop.has("sales") and not shop.currencies
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT mode(customer) AS customer, max(day) AS last_sale, count(DISTINCT receipt) AS orders"
           + (", sum(sales) AS sales" if worth else "") +
           f"\nFROM line\nWHERE customer_key IS NOT NULL\nGROUP BY customer_key\nHAVING max(day) < DATE '{since}'\nORDER BY "
           f"{4 if worth else 3} DESC, 1")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    everyone = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT customer_key) FROM line").fetchone()[0]
    if end < today - timedelta(days=1):
        notes.append(f"Counted back from {end.day} {end:%B %Y}, the last sale in your data.")
        notes = [n for n in notes if not n.startswith("Your data stops")]
    return Answer(f"Customers with no sale since {since.day} {since:%B %Y}: {len(rows):,} of {everyone:,}",
                  [_col("customer", "Customer", "text"), _col("last_sale", "Last sale", "date", "day"), _col("orders", "Sales so far"),
                   *([_col("sales", "Spent so far")] if worth else [])],
                  rows[:2000], sql, [kept], notes, len(rows))


def _still(con, base, shop, r: Report, today, last, notes, kept) -> Answer:
    """Products nobody has bought lately."""
    end = min(today, last)
    since = end - timedelta(days=r.days)
    units = ", sum(quantity) AS quantity" if shop.has("quantity") else ""
    sql = (f"WITH line AS (\n  {base}\n)\nSELECT mode(item) AS item, max(day) AS last_sale{units}\nFROM line\nWHERE item_key IS NOT NULL\n"
           f"GROUP BY item_key\nHAVING max(day) < DATE '{since}'\nORDER BY 2, 1")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    everything = con.execute(f"WITH line AS ({base}) SELECT count(DISTINCT item_key) FROM line").fetchone()[0]
    notes = [n for n in notes if not n.startswith("Sales here")] + ["Only products that were sold at least once are in this data."]
    return Answer(f"Products with no sale since {since.day} {since:%B %Y}: {len(rows):,} of {everything:,}",
                  [_col("item", "Product", "text"), _col("last_sale", "Last sale", "date", "day"), *([_col("quantity", "Units sold before")] if units else [])],
                  rows[:2000], sql, [kept], notes, len(rows))


def _unpaid(con, model, shop: Shop, r: Report, today) -> Answer:
    i = shop.invoices
    if not i:
        raise TallyError("I couldn't find invoices that say whether they were paid. Add your invoice export to see who owes you.")
    who: Part | None = i["who"]
    name, join = "NULL", ""
    if who:
        name = f"i.{_q(who.column)}" if who.table == i["table"] else f"c.{_q(who.column)}"
        if who.via:
            key = next(x.to_column for x in model.relationships if (x.table, x.column, x.to_table) == (i["table"], who.via, who.table))
            join = f"\nLEFT JOIN {_q(who.table)} AS c ON c.{_q(key)} = i.{_q(who.via)}"
    col = {k: f"i.{_q(i[k])}" for k in ("money", "left", "sofar", "status", "paid", "number", "due") if i[k]}
    amount = col["left"] if i["left"] else f"{col['money']} - coalesce({col['sofar']}, 0)" if i["sofar"] else col["money"]
    dead = f"NOT {_is(i['status'], f'{CANCELLED}|{REFUNDED}', 'i.')}" if i["status"] else "true"
    if i["left"]:
        is_open, how = f"{col['left']} > 0 AND {dead}", f"where '{i['left']}' is above zero"
    elif i["flag"]:
        is_open = f"NOT {_is(i['status'], SETTLED, 'i.')} AND {dead}" + (f" AND {col['paid']} IS NULL" if i["paid"] else "")
        how = f"where '{i['status']}' doesn't say yes"
    elif i["status"]:
        is_open = _is(i["status"], OPEN, "i.")
        words_used = [v[0] for v in con.execute(f"SELECT DISTINCT trim({col['status']}) FROM {_q(i['table'])} AS i WHERE {is_open} ORDER BY 1 LIMIT 5").fetchall()]
        how = f"where '{i['status']}' says {' or '.join(repr(v) for v in words_used)}" if words_used else f"where '{i['status']}' says so"
        if i["sofar"]:
            is_open += f" AND {amount} > 0"
    else:
        is_open, how = f"{col['paid']} IS NULL", f"with nothing in '{i['paid']}'"
    if r.kind == "settled":
        return _settled(con, shop, r, i, col, dead, name, join)
    due = f"CAST({col['due']} AS DATE)" if i["due"] else "CAST(NULL AS DATE)"
    day = f"CAST(i.{_q(i['day'])} AS DATE)" if i.get("day") else "CAST(NULL AS DATE)"
    if r.overdue and not i["due"]:
        raise TallyError("Your invoices have no due date, so I can't tell which are overdue.")
    if who and "customer" in r.where:
        is_open += f" AND {_same(name)} = {_same(_s(r.where['customer']))}"
    if r.older is not None:
        if not i.get("day"):
            raise TallyError("Your invoices have no date, so I can't tell how old they are.")
        is_open += f" AND {due if r.overdue else day} < DATE '{today - timedelta(days=r.older)}'"
    if r.period:
        is_open += f" AND {_within(r.period).replace('day ', due + ' ')}"
    number = col.get("number", "NULL")
    coins = [v for (v,) in con.execute(f"SELECT DISTINCT upper(trim(i.{_q(i['currency'])})) FROM {_q(i['table'])} AS i WHERE i.{_q(i['currency'])} IS NOT NULL "
                                       "ORDER BY 1").fetchall()] if i.get("currency") else []
    coin = f"upper(trim(i.{_q(i['currency'])}))" if len(coins) > 1 else "NULL"
    late = f"greatest(0, DATE '{today}' - due)"
    # An invoice with several lines is one invoice. Its total is on each line, or its lines add up to it.
    sql = (f"WITH line AS (\n  SELECT {number} AS invoice, {'NULL' if i['number'] else 'row_number() OVER ()'} AS line, {name} AS customer, {due} AS due, {day} AS day, {coin} AS currency, {amount} AS amount\n  FROM {_q(i['table'])} AS i"
           f"{join.replace(chr(10), chr(10) + '  ')}\n  WHERE {is_open}\n)\nSELECT invoice, any_value(customer) AS customer, min(due) AS due, "
           f"max({late}) AS days_late, any_value(currency) AS currency,\n  CASE WHEN count(DISTINCT amount) <= 1 THEN max(amount) ELSE sum(amount) END AS amount, min(day) AS day\nFROM line\n"
           f"GROUP BY invoice{'' if i['number'] else ', line'}{f'{chr(10)}HAVING min(due) < DATE {_s(today)}' if r.overdue else ''}\n"
           "ORDER BY 4 DESC NULLS LAST, 6 DESC")
    rows = [list(x) for x in con.execute(sql).fetchall()]
    small = 0
    if r.over is not None:
        small = sum(float(x[5] or 0) <= r.over for x in rows)
        rows = [x for x in rows if float(x[5] or 0) > r.over]

    def worth(which) -> str:
        """Each currency on its own."""
        sums: dict = {}
        for x in which:
            sums[x[4]] = sums.get(x[4], 0) + float(x[5] or 0)
        return " and ".join(f"{v:,.2f}{f' {c}' if c else ''}" for c, v in sorted(sums.items(), key=lambda z: str(z[0]))) or "0.00"
    late = worth([x for x in rows if x[3]]) if any(x[3] for x in rows) else ""
    count = f"count(DISTINCT {number}) + count(DISTINCT CASE WHEN {number} IS NULL THEN 1 END)" if i["number"] else "count(*)"
    n = con.execute(f"SELECT {count} FROM {_q(i['table'])} AS i{join} WHERE {is_open}{f' AND {due} < DATE {_s(today)}' if r.overdue else ''}").fetchone()[0]
    notes = [f"Counted as unpaid: invoices {how}."] + ([f"{late} of it is past its due date."] if late and not r.overdue else [])
    if i["status"] and not i["left"] and not i["sofar"]:
        part = con.execute(f"SELECT count(*) FROM {_q(i['table'])} AS i WHERE {_is(i['status'], PARTLY, 'i.')}").fetchone()[0]
        if part:
            notes.append(f"{part} part-paid invoice{'s are' if part > 1 else ' is'} in here with the full amount, because your data doesn't say how much was paid.")
    if i["unknown"] and not i["left"] and not i["flag"]:
        notes.append(f"I don't know what {' or '.join(repr(v) for v in i['unknown'][:3])} means in '{i['status']}', so those are not counted.")
    if r.by == "customer" and who and len(coins) < 2:
        sums: dict = {}
        for x in rows:
            mine = sums.setdefault(x[1], [x[1], 0, 0])
            mine[1] += float(x[5] or 0)
            mine[2] += 1
        ranked = sorted(([a, round(b, 2), c] for a, b, c in sums.values()), key=lambda x: -x[1])
        return Answer(f"Who owes you: {len(ranked):,} customers, {worth(rows)} in {len(rows):,} unpaid invoices",
                      [_col("customer", "Customer", "text"), _col("amount", "Owes"), _col("n", "Invoices")], ranked[:2000], sql,
                      [dict(name="Every invoice listed once", passed=n == len(rows) + small, detail=f"{n:,} invoices match in '{i['table']}'.")], notes, len(ranked))
    every = rows
    if r.limit:  # the biggest, or the one that has waited longest
        rows = sorted(rows, key=lambda x: -float(x[5] or 0)) if r.limit < 0 else sorted(rows, key=lambda x: str(x[2] or x[6] or "9999"))
    cols = [_col("invoice", "Invoice", "text"), _col("customer", "Customer", "text"), _col("due", "Due", "date", "day"),
            _col("days_late", "Days late"), _col("currency", "Currency", "text"), _col("amount", "Amount"), _col("day", "Date", "date", "day")]
    keep = [k for k, on in ((0, i["number"]), (1, who), (2, i["due"]), (6, not i["due"] and i.get("day")), (3, i["due"]), (4, len(coins) > 1), (5, True)) if on]
    said = f"{'Overdue' if r.overdue else 'Unpaid'} invoices{f' of {r.where['customer']}' if 'customer' in r.where else ''}{f' {'by ' if r.overdue else ''}more than {r.older} days{'' if r.overdue else ' old'}' if r.older is not None else ''}{f' over {r.over:,.2f}' if r.over is not None else ''}{f' due {say(r.period)}' if r.period else ''}: {len(rows):,}, worth {worth(rows)}"
    return Answer(said, [cols[k] for k in keep], [[x[k] for k in keep] for x in rows[:2000]], sql,
                  [dict(name="Every invoice listed once", passed=n == len(every) + small, detail=f"{n:,} invoices match in '{i['table']}'.")], notes, len(rows))


def _settled(con, shop: Shop, r: Report, i, col, dead, name, join) -> Answer:
    """What the invoices marked as paid add up to."""
    if i["left"] or i["sofar"]:
        got = f"{col['money']} - coalesce({col['left']}, 0)" if i["left"] else f"coalesce({col['sofar']}, 0)"
        test = dead
    elif i["flag"] or i["status"]:
        got, test = col["money"], f"{_is(i['status'], SETTLED, 'i.')} AND {dead}"
    else:
        got, test = col["money"], f"{col['paid']} IS NOT NULL"
    if "customer" in r.where and i["who"]:
        test += f" AND {_same(name)} = {_same(_s(r.where['customer']))}"
    day = f"CAST(i.{_q(i['day'])} AS DATE)" if i.get("day") else None
    came = f"CAST({col['paid']} AS DATE)" if i["paid"] else None
    if r.period and (came or day):
        test += f" AND {_within(r.period).replace('day ', (came or day) + ' ')}"
    coin = f"upper(trim(i.{_q(i['currency'])}))" if i.get("currency") else "NULL"
    sql = f"SELECT {coin} AS currency, sum({got}) AS amount, count(*) AS n\nFROM {_q(i['table'])} AS i{join}\nWHERE {test}\nGROUP BY 1\nORDER BY 2 DESC"
    rows = [list(x) for x in con.execute(sql).fetchall()] or [[None, 0, 0]]
    worth = " and ".join(f"{float(x[1] or 0):,.2f}{f' {x[0]}' if x[0] and len(rows) > 1 else ''}" for x in rows)
    return Answer(f"Paid so far{f' by {r.where['customer']}' if 'customer' in r.where else ''}{f', {'' if came else 'invoices of '}{say(r.period)}' if r.period else ''}: {worth}",
                  [*([_col("currency", "Currency", "text")] if len(rows) > 1 else []), _col("amount", "Paid"), _col("n", "Lines")], [x if len(rows) > 1 else x[1:] for x in rows], sql,
                  [dict(name="Counted once", passed=True, detail=f"Each line of '{i['table']}' is read once.")],
                  [f"Counted by '{i['paid']}', the day the money came in." if came else "Counted by the date of the invoice, not the day the money came in."] if r.period else [], len(rows))


# -- the page an owner opens each morning -------------------------------------------------------------
def month_of(d: date) -> Period:
    return Period(start=d.replace(day=1), end=_next(d.replace(day=1), "month"))


def so_far(today: date, unit: str) -> tuple[Period, Period]:
    """This month up to today, and the same days of the month before: a fair comparison."""
    size = {"month": 1, "quarter": 3, "year": 12}.get(unit)
    if unit == "week":
        a = today - timedelta(days=today.weekday())
        b = a - timedelta(days=7)
    else:
        i = (today.year * 12 + today.month - 1) // size * size
        a, j = date(i // 12, i % 12 + 1, 1), i - size
        b = date(j // 12, j % 12 + 1, 1)
    end = min(b + (today + timedelta(days=1) - a), a)
    if (today + timedelta(days=1)) == _next(a, unit):  # the last day: compare whole with whole
        end = a
    return Period(start=a, end=today + timedelta(days=1)), Period(start=b, end=end)


def overview(con, model, shop: Shop, today: date) -> list[tuple[str, str, Report]]:
    """(size, title, report) for each card. Follows the newest sale, so an export from last month still says something."""
    out: list[tuple[str, str, Report]] = []
    if shop.table and shop.has("sales"):
        last = con.execute(f"SELECT max(CAST({_q(shop.date)} AS DATE)) FROM {_q(shop.table)} WHERE CAST({_q(shop.date)} AS DATE) <= DATE '{today}'"
                           ).fetchone()[0]
        if last:
            # Up to the newest sale, not up to today: an export that stops on the 18th must not look like a bad month.
            now, before = so_far(last, "month")
            if shop.monthly:
                now, before = month_of(last), month_of(now.start - timedelta(days=1))
            title = "this month" if (last.year, last.month) == (today.year, today.month) else f"in {last:%B %Y}"
            at = last
            if last < today and not shop.monthly and now.end < _next(now.start, "month"):
                title += f", to {last.day} {last:%b}"
            for m, what in (("sales", "Sales"), ("orders", "Number of sales"), ("basket", "Average sale")):
                if not shop.has(m):
                    continue
                coin = f" ({shop.currencies[0]})" if shop.currencies and m != "orders" else ""
                out.append(("tile", f"{what} {title}{coin}", Report(measure=m, period=now, against=before)))
            year = Period(start=_months_before(at, 11), end=_next(at.replace(day=1), "month"))
            out.append(("wide", "Sales over the last 12 months", Report(kind="split", by="month", period=year)))
            recent = Period(start=last - timedelta(days=89), end=last + timedelta(days=1))
            if shop.has("item"):
                out.append(("half", "Best sellers, last 90 days", Report(kind="split", by="item", limit=8, period=recent)))
            if shop.has("customer"):
                out.append(("half", "Best customers, last 90 days", Report(kind="split", by="customer", limit=8, period=recent)))
            if shop.has("weekday"):
                out.append(("half", "Busiest days of the week, last 90 days", Report(kind="split", by="weekday", period=recent)))
            if shop.has("margin"):
                out.append(("half", "Where the margin comes from, last 90 days", Report(kind="split", measure="margin", by="item", limit=8, period=recent)))
            if shop.has("customer") and not shop.monthly:
                out.append(("half", "Customers who have gone quiet", Report(kind="quiet", days=90)))
    if shop.invoices:
        out.append(("half", "Unpaid invoices", Report(kind="unpaid")))
    return out


def _months_before(d: date, n: int) -> date:
    i = d.year * 12 + d.month - 1 - n
    return date(i // 12, i % 12 + 1, 1)


# -- reading a question -----------------------------------------------------------------------------
BY_WORDS = {
    "item": r"items?|products?|(?:job|service|product|work|treatment) types?|things?|services?|treatments?|(?:kinds?|types?|sorts?) of (?:work|jobs?|products?|items?|services?)|work|jobs?|articles?|dishes|dish", "category": r"categor(?:y|ies)|departments?|product types?",
    "customer": r"customers?|clients?|buyers?|members?|guests?|patients?|students?|shoppers?|people|person|who", "staff": r"staff(?: members?)?|team(?: members?)?|employees?|cashiers?|sellers?|servers?|baristas?|bartenders?|assistants?|instructors?|drivers?|groomers?|stylists?|therapists?|technicians?|barbers?|engineers?|instructors?|teachers?|trainers?|waiters?|sales ?persons?|sales ?people|served by|who served",
    "payment": r"payment (?:types?|methods?)|payments?|how (?:people|they|customers) (?:paid|pay)", "place": r"spots?|pitch(?:es)?|venues?|outlets?|stores?|shops?|branch(?:es)?|locations?|sites?|towns?|cit(?:y|ies)|places?",
    "currency": r"currenc(?:y|ies)",
    "weekday": r"(?:days? of (?:the )?week|weekdays?)", "hour": r"hours?(?: of (?:the )?day)?|times? of (?:the )?day",
}
MONEY_WORDS = r"sales?|invoiced|billed|revenues?|takings?|turnover|income|money|earnings?|sales figures?|sales totals?"
FILL = FILLER | set("""usually normally typically mostly often regularly far so business shop store company made make makes take took taken taking earn earned bring brought sell selling sold sale
 buy buys bought spend spends spent order ordered orders ordering generated do doing doin did overall altogether currently now right got get
 done come comes coming came going much many value amount worth whats what's who's whos hows how's figures figure numbers ones one please our their most by been have
 from at were am i'm i've anything ever altogether person popular single everything lot put through ship shipped business actually really still already install installed installing fit fitted bake baked cook cooked deliver delivered serve served issue issued
 charge charged bill billed invoice invoiced collected need worth roughly about exactly just off back bringing paying making selling buying ordering month's week's year's quarter's today's
""".split())
KEYLIKE = r"(^|_)(id|no|number|num|code|zip|phone|year|sku)($|_)"
SLOW = r"(?:in |over |for )?(?:a|the)? ?(?:while|long time|ages)"


def read(model: SemanticModel, shop: Shop, con, question: str, today: date) -> Report | None:
    """A report, if every word of the question is accounted for. None leaves it to the other readers."""
    text = " " + re.sub(r"[?!,;:\"()]", " ", _bare(question).replace("’", "'")).replace("'s ", " ").strip() + " "
    text = re.sub(r"\s+", " ", re.sub(r" [-–—/&+.'*]+ ", " ", text))
    # "This December against last December" is two years, said by the month.
    if h := re.search(rf"\b(?:this )?({'|'.join(MONTHS)})\b.*\blast \1\b", text):
        m = MONTHS.index(h[1]) + 1
        y = today.year if m <= today.month else today.year - 1
        text = re.sub(rf"(?<!last )\b(?:this )?{h[1]}\b", f"{h[1]} {y}", text, count=1).replace(f"last {h[1]}", f"{h[1]} {y - 1}")
    text = re.sub(rf" (?:last|this past) ({'|'.join(MONTHS)}) ", r" \1 ", text)
    if not shop.invoices or shop.invoices["table"] != shop.table:
        text = re.sub(r" (?:money )?(?:came|come|coming) in ", " sales ", text)
    text = everyday(text, today)
    before_tax = False
    tax_ = r"(?:vat|sales tax|tax|taxes|gst|tva)"
    if shop.has("net"):
        text, hits = re.subn(rf" (?:net (?=(?:{MONEY_WORDS}) )|(?:before|excluding|excl|ex|without|net of|not including|minus|less) (?:the |any )?{tax_} )", " ", text)
        before_tax = hits > 0
    elif "tax" in shop.parts and shop.with_tax is None and re.search(rf" net (?:{MONEY_WORDS}) | (?:before|excluding|excl|ex|without|net of|minus|less) (?:the |any )?{tax_} ", text):
        raise Stop("clarify", "Your data has a tax column, but doesn't say whether the sales figure includes it. Tax and sales are both here to compare.", ["total tax", "total sales"])
    text = re.sub(rf" (?:including|incl|inc|with) (?:the )?{tax_} ", " ", text) if shop.with_tax else text
    text = re.sub(r" (?:christmas|xmas)(?: day)? ", " 25 december ", text)
    if h := re.search(r" (?:is|are|am) (?:the |my |our )?(?:business|we|i|things|sales) (?:doing |going )?(?:better|worse|up|down) (?:than|on|from) (?:last|the previous) (week|month|quarter|year) $", text):
        text = f" sales this {h[1]} vs last {h[1]} "

    def take(pattern: str):
        nonlocal text
        hit = re.search(rf"(?<=\s)(?:{pattern})(?=\s)", text)
        if hit:
            text = re.sub(r"\s+", " ", text[:hit.start()] + " " + text[hit.end():])
        return hit

    def n(x):
        return NUMBER.get(x) or int(x)
    number = rf"(\d{{1,4}}|{'|'.join(NUMBER)}|six|twelve)"
    NUMBER.update(six=6, twelve=12)

    where: dict[str, str] = {}
    without: dict[str, str] = {}
    if "currency" in shop.parts and (h := take(r"(?:in |of )?(?:(euros?|eur)|(pounds?(?: sterling)?|sterling|gbp)|((?:us )?dollars?|usd))")):
        where["currency"] = "EUR" if h[1] else "GBP" if h[2] else "USD"
    taxed = re.search(r" (?:vat|tax|taxes|gst|sales tax|tva) ", text)
    waiting = not taxed and re.search(r"\b(unpaid|overdue|owes?|owing|owed|outstanding|(?:haven't|not|hasn't|havent|hasnt|not been|haven't been|hasn't been)(?: been)? paid|(?:late|open) (?:invoices|bills|payments)"
                                      r"|invoices? (?:are|is) (?:late|open)|(?:days?|weeks?|months?) late|(?:waiting|wait) (?:on|for|to be paid)|to be paid|awaiting payment|paid late|chase|chasing|behind (?:on|with)|is (?:\S+ ){1,4}behind)\b", text)
    if waiting and (shop.invoices or not re.search(r" (?:we|i) (?:still )?owe ", text)):
        if not shop.invoices:
            raise Stop("refuse", "This data doesn't say which sales were paid, so I can't tell who owes you. Add your invoice list with a paid or status column.")
        before_ = text if shop.invoices["due"] else ""
        older = take(rf"(?:for )?(?:more than|over|older than|at least) {number} (days?|weeks?|months?)(?: old| ago| late| overdue)?")
        days = round(n(older[1]) * {"d": 1, "w": 7, "m": 30.4375}[older[2][0]]) if older else None
        over = take(r"(?:for |of |worth )?(?:over|above|more than|bigger than) [£$€]?(\d[\d,]*(?:\.\d+)?)(?: pounds| dollars| euros)?")
        if not older and (h := take(rf"(?:from |sent |issued )?before ({'|'.join(MONTHS)})(?: (20\d\d))?")):
            m = MONTHS.index(h[1]) + 1
            days = (today - date(int(h[2]) if h[2] else today.year if m <= today.month else today.year - 1, m, 1)).days
        if not older and (h := take(rf"{number} (days?|weeks?|months?) (?:late|overdue|or more late)")):
            days = round(n(h[1]) * {"d": 1, "w": 7, "m": 30.4375}[h[2][0]])
        both = take(r"(?:paid|settled) (?:vs|versus|against|and|or|compared to) (?:unpaid|outstanding)|(?:unpaid|outstanding) (?:vs|versus|against|and|or|compared to) paid")
        if both:
            take("invoices?|sales|how much is")
            if _left(text):
                return None
            raise Stop("clarify", "Those are two reports. Which one first?", ["how much have we been paid", "how much is unpaid"])
        overdue = bool(take(r"overdue|late")) or bool(older and re.search("late|overdue", older[0])) or bool(days and re.search(r" (?:days?|weeks?|months?) (?:late|overdue) ", before_))
        by_who = None
        if re.search(r" (?:which|what|who|by|per) ", text) and re.search(r" (?:most|by|per|biggest) ", text) and (h := take(rf"(?:which |what |by |per |each )?(?:{BY_WORDS['customer']})")):
            by_who = "customer"
            take("most|the most|biggest|by|per")
        one_ = take(r"(?:the )?(?:my |our )?(?:oldest|longest|earliest|biggest|largest|most overdue)")
        books = Shop("", "", {"customer": shop.invoices["who"]})
        who = next((v for loose in (False, True) if (v := _named(con, model, books, "customer", text, loose))), None) if shop.invoices["who"] else None
        if who:
            text = text.replace(who[1], " ", 1)
        while take(r"unpaid|owes?|owing|owed|outstanding|haven't|not|hasn't|havent|hasnt|been|paid|yet|open|invoices?|orders?|jobs?|customers?|clients?|people|bills?|payments?|us|me|money|total|still"
                   r"|behind|on|with|how much is|waiting|wait|awaiting|to be|chase|chasing|should|need|amount|everyone|anyone|right now|days|by"):
            pass
        return Report(kind="unpaid", overdue=overdue, older=days, by=by_who, over=float(over[1].replace(",", "")) if over else None, limit=(-1 if re.search("big|larg", one_[0]) else 1) if one_ else None,
                      where={"customer": who[0]} if who else {}) if not _left(text) else None
    before = text
    if shop.invoices and not taxed and not re.search(r" (?:by|in|with) (?:card|cash|cheque|check|paypal|bank|transfer) ", text) and (re.search(r" (?:been|got|get|gotten) paid | (?:has|have|did) (?:\S+ ){0,4}(?:paid|pay) (?:(?:me|us) |$)|(?:actually|already) (?:been )?paid | paid invoices |^ (?:how much (?:was |did we |have we |have i |did i )?|total |what was |money )(?:paid|received|came in|collected|receive|collect) ", text)):
        who = next((v for loose in (False, True) if (v := _named(con, model, Shop("", "", {"customer": shop.invoices["who"]}), "customer", text, loose))), None) if shop.invoices["who"] else None
        if who:
            text = text.replace(who[1], " ", 1)
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        while take(r"been|got|gotten|paid|pay|received|receive|came in|collected|collect|invoices?|money|total|us|me|customers?|clients?|people"):
            pass
        if not _left(text):
            return Report(kind="settled", where={"customer": who[0]} if who else {}, period=period)
        text = before
    if re.search(r" (?:how long|how many days|how quickly|how fast|days to pay|slowest payers?|pays? (?:the )?(?:slowest|latest|late|fastest|quickest)|slow to pay|takes? (?:the )?longest to pay) ", text) and re.search(r" pay(?:s|ers?|ing)? ", text):
        by = None
        if take(r"(?:which |who |what )?(?:customers?|clients?|people|who)? ?(?:is |are )?(?:the |my )*(?:slowest payers?|slow to pay|takes? (?:the )?longest to pay|pays? (?:the )?(?:slowest|latest|late|fastest|quickest))"):
            by = "customer"
        fast = " fast" in question.lower() or " quick" in question.lower()
        who = next((v for loose in (False, True) if (v := _named(con, model, Shop("", "", {"customer": shop.invoices["who"]}), "customer", text, loose))), None) if shop.invoices and shop.invoices["who"] else None
        if who:
            text = text.replace(who[1], " ", 1)
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        while take(r"how long|how many days|how quickly|how fast|days|usually|normally|average|typically|on average|it takes?|takes?|taking|to pay|pay|pays|paying|paid|customers?|clients?|people|they|me|us|invoices?|get|my|an?|the|before|until|i"):
            pass
        return Report(kind="paydays", by=by, lowest=bool(by and fast), where={"customer": who[0]} if who else {}, period=period) if not _left(text) else None
    if not shop.table:
        return None
    # What the owner calls them: the 'Owner' column holds the customers, so "owners" are customers.
    for k, usual in (("customer", "customers"), ("staff", "staff"), ("item", "products")):
        if k in shop.parts and (own := words(shop.parts[k].column)) and not re.fullmatch(BY_WORDS[k], own[-1]) and own[-1] not in FILL | {"name", "description", "title", "sku", "email"}:
            text = re.sub(rf" {re.escape(plural(singular(own[-1])))} ", f" {usual} ", text)
    codes = next((c.name for c in model.table(shop.table).columns if c.kind is Kind.text and re.search(r"(^|_)(discount|coupon|promo|voucher)(_|$)", c.name) and not re.search("detail|type", c.name)), None)
    if codes and (h := take(r"(?:how many|number of|what (?:percentage|percent|share) of) (?:my |our )?(?:orders|sales|people|customers|transactions) (?:used|use|had|with|redeemed|were made with|came with)(?: an?| any| the)? (?:discount|coupon|promo|voucher)s?(?: codes?)?")):
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        return Report(kind="used", measure="orders", named=codes, period=period) if not _left(text) else None
    if take(r"(?:how many |number of )?(?:customers|clients|members|people|contacts|names)(?: (?:do i have|are there|have i got|do we have|are))? (?:on|in) (?:my|our|the) (?:customer |client |contact |member )?(?:list|books|database|files?|system)"):
        return Report(kind="listed", measure="customers") if not _left(text) else None
    if pair := _pair(con, model, shop, text):
        named, where_, rest = pair
        text = rest
        period, against = _periods(take, text_of=lambda: text, today=today, model=model)
        while take(rf"compared|compare|to|with|vs|versus|against|or|and|than|{MONEY_WORDS}|which|earns?|sells?|makes?|brings?|more|most|money|better|does|split|between|in"):
            pass
        return Report(kind="split", by="category", named=named, where={"category": where_}, period=period) if not against and not _left(text) else None
    mine = re.search(r" (?:do|did|have|had|has|am|are|were|was) (?:i|we)(?: \w+)? (?:spend|spent|spending) | (?:my|our|total|monthly|biggest|what|all|the|by|on|of|in) (?:\w+ )?(?:expenses?|spending|outgoings|expenditure) |^ (?:expenses?|spending|outgoings) "
                     r"| (?:did|have|do) (?:i|we) pay (?:for|to|my|our|out)? ?", text)
    if shop.expenses and (re.search(r" (?:after|minus|less|without|before|net of|once you take off) (?:the |my |our |all )?(?:expenses|costs|outgoings|spending) ", text)
                          or not shop.has("margin") and re.search(r" (?:profit|profits|margin|net income|left over) ", text)):
        take(r"(?:after|minus|less|net of|once you take off) (?:the |my |our |all )?(?:expenses|costs|outgoings|spending)|(?:net )?(?:profits?|margin|income)|left over")
        while take(r"(?:net )?profits?|expenses|costs|outgoings|spending|after|minus|less|without|sales|takings|total|left|over|money"):
            pass
        period, against = _periods(take, text_of=lambda: text, today=today, model=model)
        return Report(kind="left", period=period) if not against and not _left(text) else None
    if mine and shop.expenses and shop.expenses is not shop:
        said = re.sub(r" (?:spend|spent|spending|expenses?|outgoings|expenditure|pay|paid) (?:for |to |on |with |at )?", " sales ", text)
        said = re.sub(r" (?:suppliers?|vendors?) ", " place ", re.sub(r" sales (?:\w+ )??sales ", " sales ", said))
        try:
            got = read(model, replace(shop.expenses, expenses=None, missed=shop.missed), con, said, today)
        except Stop:
            got = None
        if got and got.kind in ("figure", "split", "largest"):
            return got.model_copy(update=dict(spending=True))
        raise Stop("refuse", f"I can answer that from '{shop.expenses.table}', but not in these words. Try 'expenses by category' or 'what did we spend in november'.")
    if not shop.invoices:  # "How much did Ann pay in March" is what Ann bought
        text = re.sub(r"(?<= did )(.{2,40}?) pay (?:me |us )?", r"\1 spend ", text)
    if mine and not shop.labels:
        raise Stop("refuse", "This data holds your sales, not what you spend, so I can't answer that. Add a list of your expenses under Your data and I can.")
    # Words this layer has no meaning for, such as "balance over 500", belong to the general reader.
    going_out = re.search(r" (?:un)?(?:shipped|ship|sent|send|posted|posting|post|dispatched|dispatch|fulfilled|selling|sold|moving) ", text)
    if quiet := not going_out and take(r"(?:hasn't|haven't|hasnt|havent|has not|have not|not|no longer|stopped|didn't|did not|gone quiet|quiet|lapsed|inactive|lost)"):
        since = take(rf"since (?:the )?(?:(?:start|end) of )?({'|'.join(MONTHS)})")
        if not since and (h := re.search(rf" (?:in|during|this) ({MONTHS[today.month - 1]}|month) ", text)) and (h[1] != "month" or " this month " in text):
            text = text.replace(h[0], " ", 1)
            since = re.match(r"(.*)", MONTHS[today.month - 1])
        unit = None if since else take(rf"(?:in|for|over|since)?\s?(?:the )?(?:last |past |more than |over )?(?:{number} )?(days?|weeks?|months?|years?)")
        days, exact = 90, None
        if unit:
            days = (n(unit[1]) if unit[1] else 1) * {"d": 1, "w": 7, "m": 30.4375, "y": 365.25}[unit[2][0]]
        if since:
            m = MONTHS.index(since[1]) + 1
            days = max(1, (today - date(today.year if m <= today.month else today.year - 1, m, 1)).days)
            exact = Period(start=today - timedelta(days=days), end=today + timedelta(days=1))
        about = take(r"customers?|clients?|who|people|buyers?")
        bought = take(r"seen|heard from|ordered|order|bought|buy|buying|purchased|visited|come back|been back|returned|shopped|ordering|invoiced|billed|worked for|served|sold to|been in|been") or quiet[0] in (
            "quiet", "gone quiet", "lapsed", "inactive", "lost")
        take(rf"{SLOW}|recently|lately|any more|anymore")
        take("anything|seen|heard from")
        return Report(kind="quiet", days=round(days), period=exact) if about and bought and not _left(text) else None

    if h := take(r"(?:which |what )?(?:products?|items?|things?|stock)?(?: (?:is|are))? ?(?:not selling|aren't selling|isn't selling|arent selling|never sell|don't sell|dont sell|doesn't sell|"
                 r"no longer sell|not moving|haven't sold|hasn't sold|havent sold|not sold|not been sold|haven't been sold)"):
        unit = take(rf"(?:in|for|over|since)?\s?(?:the )?(?:last |past )?(?:{number} )?(days?|weeks?|months?|years?)")
        days = (n(unit[1]) if unit[1] else 1) * {"d": 1, "w": 7, "m": 30.4375, "y": 365.25}[unit[2][0]] if unit else 30
        take("which|what|products?|items?|things?|any|anything|at all|recently|lately|well")
        return Report(kind="quiet", by="item", days=round(days)) if shop.has("item") and not _left(text) else None
    if h := take(r"(?:when (?:did|was|were)|what (?:day|date) did|last time)(?= .*\b(?:last|time|recently|visit|order|buy|come|in|here|bought|ordered|visited|came)\b)"):
        who = next(((k, v) for k in ("customer", "item") if k in shop.parts for loose in (False, True) if (v := _named(con, model, shop, k, text, loose))), None)
        if who:
            text = text.replace(who[1][1], " ", 1)
            while take("last|we|visit|visited|order|ordered|buy|bought|come|came|in|here|sell|sold|sale|most recently|recently|time|have|had"):
                pass
            return Report(kind="seen", where={who[0]: who[1][0]}) if not _left(text) else None
        return None
    if "receipt" in shop.parts and shop.has("item") and take(
            r"(?:which |what )?(?:products?|items?|things?|services?) (?:do |are |get |sell |go )*(?:people |customers |they )?(?:usually |often |mostly )?(?:sell|sold|go|bought|buy|ordered|order)? ?(?:well |best |most )?(?:often )?together(?: most| best| often| most often)?"):
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        return Report(kind="together", measure="orders", period=period) if not _left(text) else None
    if h := take(r"(?:what (?:else )?(?:do |did |gets? |is |are |sells? )?(?:people |customers |they |we )?(?:else )?(?:usually |often |mostly |also )?(?:buy|bought|sold|sell|order|ordered|go|goes|sells)?"
                 r" ?(?:together )?with)|(?:bought|sold|ordered|goes) together with"):
        got = next((v for loose in (False, True) if shop.part("item") and (v := _named(con, model, shop, "item", text, loose))), None)
        if got and "receipt" in shop.parts:
            text = text.replace(got[1], " ", 1)
            period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
            return Report(kind="together", measure="orders", where={"item": got[0]}, period=period) if not _left(text) else None
        return None
    if re.search(r" (?:how much (?:is|are|does|do|for)|what (?:is|are|does) the price of|what's the price of|price of) (?!the (?:average|total)|my|our|we|i|it\b)", text) and "item" in shop.parts and (
            _named(con, model, shop, "item", text, False)) and not re.search(r" (?:make|made|bring|sold|sell|earn|total|average|worth|sales) ", text):
        raise Stop("refuse", "This data says what was sold, not what is on your price list. I can tell you how many were sold, or how much they brought in.")

    if h := re.search(rf" (?:booked|bookings|appointments|diary|booked in)(?: in)? (?:for|in|on) (?:(\d{{1,2}})(?:st|nd|rd|th)? (?:of )?)?({'|'.join(MONTHS)}) ", text):
        m = MONTHS.index(h[2]) + 1
        y = today.year if m >= today.month else today.year + 1
        if (day := date(y, m, 1)) and (h[1] or m != today.month) and con.execute(f"SELECT count(*) FROM {_q(shop.table)} WHERE CAST({_q(shop.date)} AS DATE) > DATE '{today}'").fetchone()[0]:
            try:
                p = Period(start=day.replace(day=int(h[1])), end=day.replace(day=int(h[1])) + timedelta(days=1)) if h[1] else month_of(day)
            except ValueError:
                p = None
            text = text.replace(h[0], " ", 1)
            while take(r"how much|is|money|anyone|anything|anybody|sales|worth|clients?|customers?"):
                pass
            if p and p.start > today:
                return Report(kind="ahead", measure="orders", period=p) if not _left(text) else None
    due_ = shop.invoices and shop.invoices["due"] and take(r"(?:(?:falls?|is|are|be|come|comes|coming) )?due (?:for payment )?(?:in |on |by )?(?:the )?(this week|next week|this month|next month|today|tomorrow|soon|(?:next|coming) (?:7|14|30) days)")
    due_in = None
    if not due_ and shop.invoices and shop.invoices["due"] and (h := take(rf"(?:(?:is|are|be|falls?) )?due (?:in |by |during )({'|'.join(MONTHS)})")):
        m = MONTHS.index(h[1]) + 1
        due_in, due_ = month_of(date(today.year + (m < today.month - 6) - (m > today.month + 6), m, 1)), h
    if due_:
        monday = today - timedelta(days=today.weekday())
        first = today.replace(day=1)
        one = timedelta(days=1)
        window = {"this week": (monday, monday + 7 * one), "next week": (monday + 7 * one, monday + 14 * one), "this month": (first, _next(first, "month")),
                  "next month": (_next(first, "month"), _next(_next(first, "month"), "month")), "today": (today, today + one), "tomorrow": (today + one, today + 2 * one)
                  }.get(due_[1]) or (today, today + (int(re.search(r"\d+", due_[1])[0]) if re.search(r"\d", due_[1]) else 14) * one)
        while take(r"invoices?|bills?|payments?|money|unpaid|owed|which|coming|total"):
            pass
        return Report(kind="unpaid", period=due_in or Period(start=window[0], end=window[1])) if not _left(text) else None
    if h := take(r"(?:(?:for |in |during )?(?:the )?(next|coming|following) (week|month|7 days|weekend)|(tomorrow)|(?:coming up|upcoming|ahead|in the diary|still to come|in the calendar|(?:in the )?future))"):
        if shop.hour is None and not shop.date or not con.execute(f"SELECT count(*) FROM {_q(shop.table)} WHERE CAST({_q(shop.date)} AS DATE) > DATE '{today}'").fetchone()[0]:
            raise Stop("refuse", "I report what is in the data. I don't predict the future, and there is nothing booked ahead in it.")
        ahead = None
        if h[1] or h[3]:
            monday = today + timedelta(days=7 - today.weekday())
            ahead = (Period(start=today + timedelta(days=1), end=today + timedelta(days=2)) if h[3] else month_of(_next(today.replace(day=1), "month")) if h[2] == "month"
                     else Period(start=today + timedelta(days=1), end=today + timedelta(days=8)) if h[2] == "7 days"
                     else Period(start=monday - timedelta(days=2 if today.weekday() < 5 else -5), end=monday + timedelta(days=0 if today.weekday() < 5 else 7)) if h[2] == "weekend"
                     else Period(start=monday, end=monday + timedelta(days=7)))
        who = {}
        for what in ("staff", "customer", "item", "category"):
            if what in shop.parts and (v := _named(con, model, shop, what, text, False)):
                who[what] = v[0]
                text = text.replace(v[1], " ", 1)
        while take(r"how much|money|worth|value|bookings?|booked|appointments?|jobs?|sessions?|classes|orders?|customers?|clients?|sales|anything|anyone|busy|there|in"):
            pass
        if _left(text) or re.search(r" (?:will|expect|predict|forecast) ", text):
            raise Stop("refuse", "I report what is in the data. I don't predict the future, but I can list what is already booked: try 'bookings next week'.")
        return Report(kind="ahead", measure="orders", period=ahead, where=who)
    kinds = []
    for key, pattern in (("no-show", r"no.?shows?(?: ups?)?|(?:don't|doesn't|dont|do not) (?:show|turn) up|didn't (?:show|turn) up|did not (?:show|turn) up"), ("cancelled", r"cancell?ations?|cancels?|cancell?ed(?: (?:orders|bookings|appointments|sales|jobs))?|void(?:s|ed)?(?: (?:sales|orders|items))?"),
                         ("failed", r"(?:failed|declined) (?:payments?|sales|orders|transactions|charges)|(?:payments?|charges|transactions) (?:have |has )?(?:failed|declined)|failures")):
        if any(k in shop.parts for k in ("status", "type", "void")) and take(rf"(?:{pattern})"):
            kinds.append(key)
    if kinds and not re.search(r" (?:excluding|without|except|not) ", text):
        who = {}
        for what in ("staff", "customer", "item"):
            if what in shop.parts and (v := _named(con, model, shop, what, text, False)):
                who[what] = v[0]
                text = text.replace(v[1], " ", 1)
        period, against = _periods(take, text_of=lambda: text, today=today, model=model)
        by = None
        for what in ("customer", "staff", "item"):
            if by is None and shop.has(what) and what not in who and take(rf"(?:by|per|which|what|whose|who are the|for each)? ?(?:{BY_WORDS[what]})"):
                by = what
        while take(r"rate|percentage|most|that|did|do|does|have|has|lose|lost|losing|cost|costs|money|orders?|bookings?|appointments?|sales?|payments?|and|worth|to|us|me|were|number|total|there|rate"):
            pass
        return Report(kind="undone", measure="orders", by=by, status=kinds, period=period, where=who) if not against and not _left(text) else None
    if re.search(r" (?:haven't|not|hasn't|havent|yet to|still to|need to|to|waiting to|un)(?: be| been| yet| i| we)* ?(?:shipped|ship|sent|send|posted|posting|post|dispatched|dispatch|fulfilled|go out|gone out) | (?:unshipped|unfulfilled|undispatched) ", text) and "receipt" in shop.parts:
        while take(r"haven't|havent|hasn't|not|yet|still|need|needs|to|waiting|be|been|shipped|ship|sent|send|posted|posting|post|dispatched|dispatch|fulfilled|go|gone|out|unshipped|unfulfilled|undispatched|orders?|parcels?|packages?|any|customers?|left"):
            pass
        return Report(kind="unsent", measure="orders") if not _left(text) else None
    if "customer" in shop.parts and (h := take(r"(?:repeat|returning|regular|loyal) (?:customers?|clients?|buyers?|members?|guests?)|(?:my |our |the )?regulars|(?:customers?|clients?|people|buyers?|who)(?: (?:has|have|had))? "
                                               r"(?:bought|ordered|came|come|visited|purchased|shopped|been)(?: (?:in|back|from us|from me|with us))? (?:more than once|twice or more|again|at least twice|more than one time)|(?:came|come) back")):
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        take(r"customers?|clients?|people|who")
        return Report(kind="repeat", measure="orders", period=period) if not _left(text) else None
    if "customer" in shop.parts and take(r"(?:which |what )?(?:customers?|clients?|people|buyers?|who)(?: (?:has|have|had))?(?: only)? (?:bought|ordered|came|come|visited|purchased|shopped|been)(?: (?:in|back|from us))?(?: only| just)? once|one.?time (?:customers|clients|buyers)"):
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        take(r"only|just")
        return Report(kind="repeat", measure="orders", lowest=True, period=period) if not _left(text) else None
    figure = r"[£$€]?(\d[\d,]*(?:\.\d+)?)"
    if "customer" in shop.parts and shop.has("sales") and (h := take(rf"(?:customers?|clients?|people|buyers?|who)(?: (?:who|that))?(?: (?:has|have|had))? (?:spent|spend|spends|bought) (?:more than|over|above|at least) {figure}(?: pounds| dollars| euros)?")):
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        return Report(kind="repeat", over=float(h[1].replace(",", "")), period=period) if not _left(text) else None
    if h := take(rf"(?:how many |number of |which |on how many )?days (?:were |was |did |have |are )?(?:we |i |the shop |it )?(?:been )?(?:open|trade|trading|traded|sell anything|work|worked)"
                 rf"|(?:how many |number of |which |on how many )?days (?:were |did |have |with |had )?(?:we |i )?(?:take|make|sell|sales|taken|made|took|do|earn)?(?: of)? ?(?:more than|over|above|at least) {figure}"):
        period, _ = _periods(take, text_of=lambda: text, today=today, model=model)
        return Report(kind="days", period=period, over=float(h[1].replace(",", "")) if h[1] else None) if shop.has("day") and shop.has("sales") and not _left(text) else None
    for what in ("customer", "item", "category", "staff", "place"):
        if shop.has(what) and re.fullmatch(rf" (?:please )?(?:(?:list|show|give|see|name)(?: me)? |what |which |who are )?(?:all |every |are |of )*(?:the |my |our )*(?:{BY_WORDS[what].removesuffix('|who')})(?: (?:do |have )?(?:we|i)(?: \w+)?)?(?: list)? ", text) and (
                not re.search(r" (?:best|top|most|sell most|need|lost|lose) ", text)) and (re.search(r" (?:list|show|all|every|name|do we|do i|are|have we) ", text)):
            return Report(kind="names", by=what, measure="orders")

    # "Gross sales", "tips", "shipping": other figures the sales list has, asked for by name.
    def now() -> str:
        return text
    column = how = None
    if take(r"(?:refunds?|returns?) (?:rate|percentage|percent)|(?:refunds|returns) as (?:a |an )?(?:percentage|percent|share)(?: of (?:my |our )?(?:total )?(?:sales|revenue))?"
            r"|what (?:percentage|percent|share) of (?:my |our )?(?:sales|orders|revenue) (?:is|are|was|were|gets?|got) (?:refunded|returned|refunds|returns)"):
        period, against = _periods(take, text_of=now, today=today, model=model)
        return Report(kind="ratio", how="share", period=period) if shop.has("refunds") and not against and not _left(text) else None
    named = {p.column for k, p in shop.parts.items() if p.table == shop.table and k != "refund"}
    for c in sorted((c for c in model.table(shop.table).columns if c.kind is Kind.number and c.name not in named), key=lambda c: -len(c.name)):
        ws = [w for w in words(c.name) if w not in ("amount", "total", "value", "order", "item", "line")] or words(c.name)
        if re.search(KEYLIKE, c.name) or not set(words(c.name)) - {"amount", "total", "value", "sale", "sales"} or ws[-1] in ("price", "id", "percent", "rate") or c.role in ("key", "reference"):
            continue
        text = re.sub(r" (?:how many|number of) (?=tips? |gratuit)", " how much ", text)
        many = f"{re.escape(' '.join(ws[:-1] + [singular(ws[-1])]))}s?"
        if h := re.search(rf"(?<= )(?:total |overall )?(?:{many})(?: (?:total|amount|costs?|charged|collected|taken|given))?(?= )", text):
            shop_ = r"(?:the |my |our |all |any |card |stripe |paypal |sumup |square |etsy |shopify )*"
            off = re.search(rf" (?:net )?(?:{MONEY_WORDS}|income|take home|left)?(?: [a-z ]*?)? ?(?:after|minus|less|net of|without|excluding) {shop_}$", text[:h.start()])
            # Fees come off what was sold. Shipping only does when the order's total has it in it.
            if off and ({"fee", "fees", "commission"} & set(words(c.name)) or shop.per_order and {"shipping", "delivery", "postage"} & set(words(c.name))):
                text = re.sub(rf" (?:after|minus|less|net of|without|excluding) {shop_}$", " ", text[:h.start()]) + text[h.end():]
                while take(rf"(?:net |total )?(?:{MONEY_WORDS}|income|left|take home)|net"):
                    pass
                period, against = _periods(take, text_of=now, today=today, model=model)
                return Report(kind="ratio", how="after", column=c.name, period=period) if not against and not _left(text) else None
            if re.search(r" (?:excluding|without|except|minus|less|not|no|before|after) (?:\S+ (?:and|or) )?$", text[:h.start()]):
                return None
            if ws == ["refunded"] or ws == ["refund"] or ws == ["sale"]:
                continue
            column = c.name
            if re.search(r" (?:average|avg|typical|mean) $", text[:h.start()]) and c.name != "discount":
                how = "average"
                text = re.sub(r" (?:average|avg|typical|mean) $", " ", text[:h.start()]) + text[h.start():]
                text = re.sub(rf" (?:{many}) ", " ", text)
            elif g := re.search(r" as (?:a |an )?(?:percentage|percent|share|proportion|%)(?: of (?:my |our |the )?(?:total )?(?:sales|revenue|takings|turnover|income))? "
                                r"| what (?:percentage|percent|share|proportion) of (?:my |our |the )?(?:total )?(?:sales|revenue|takings|turnover|income) (?:is|are|goes? (?:on|to|in)|was|were) ", text):
                how = "share"
                text = re.sub(rf" (?:{shop_})?(?:{many}) ", " ", text.replace(g[0], "  ", 1) + " ")
            if how:
                text = re.sub(r"\s+", " ", f" {text} ")
                period, against = _periods(take, text_of=now, today=today, model=model)
                where = {}
                for what in ("staff", "customer", "place", "payment"):
                    if what in shop.parts and (v := _named(con, model, shop, what, text, False)):
                        where[what] = v[0]
                        text = text.replace(v[1], " ", 1)
                take("per (?:sale|order|customer|transaction)")
                return Report(kind="ratio", how=how, column=column, period=period, where=where) if not against and not _left(text) else None
            text = re.sub(r"\s+", " ", text[:h.start()] + " sales " + text[h.end():])
            text = re.sub(r" (?:stripe|paypal|etsy|shopify|square|woocommerce|ebay|amazon|sumup) ", " ", text)
            text = re.sub(r" (?:give away|given away|give|given|charged?|collect(?:ed)?|pay|paid) ", " ", text)
            text = re.sub(r" (?:sales )?(?:in|on|for|of) sales ", " sales ", text)
            if re.search(r" how much ", text):
                text = re.sub(r" (?:did|do|have|has) (?:customers|clients|people|buyers|they) ", " ", text)
            break
    region = _region(con, model, shop, text)
    if region:
        text = text.replace(f" {region[2]} ", " ", 1)
        take(r"(?:from|in|to|within)(?= )")
    weekday = per = hours = None
    days_ = "|".join(d.lower() for d in WEEKDAYS)
    two_days = None
    if h := take(rf"(?:on |are |is |do |does )?({days_})s?(?: (?:sales|better|busier))* (?:or|and|vs|versus|against|than|compared (?:to|with))(?: on)? ({days_})s?"):
        two_days = MANY.join((h[1].capitalize(), h[2].capitalize()))
        take(r"(?:which is |is |are )?(?:better|busier|best|busiest|quieter|worse)")
    if h := take(rf"(?:on )?an? (?:average|typical|normal|usual) ({days_})"):
        weekday, per = h[1].capitalize(), "day"
    elif h := take(rf"(?:on |on the |this |last |this past )({days_})(?: just gone)?"):
        # "What did we take on Saturday" is one Saturday, "on Saturdays" is all of them.
        back = (today.weekday() - WEEKDAYS.index(h[1].capitalize())) % 7
        that = today - timedelta(days=back or (0 if h[0].startswith("this ") else 7))
        text = f" {that.day} {MONTHS[that.month - 1]} {that.year}{text}"
    elif h := take(rf"(?:on |on a |every |each |for )?({days_})s?"):
        weekday = h[1].capitalize()
    elif h := take(r"(?:last|this|this past|over the|at the|the) weekend"):
        sat = today - timedelta(days=(today.weekday() - 5) % 7)
        sat = sat - timedelta(days=7) if h[0].startswith("last") and today.weekday() >= 5 else sat
        sun = sat + timedelta(days=1)
        text = f" from {sat.day} {MONTHS[sat.month - 1]} {sat.year} to {sun.day} {MONTHS[sun.month - 1]} {sun.year}{text}"
    if two_days:
        weekday = two_days
    parted = bool(take(r"(?:on |at |do we |are |by )?(?:the )?(?:weekends?|weekdays?)(?: sales)? (?:vs|versus|or|against|and|compared (?:to|with)|than)(?: on| at)?(?: the)? (?:weekends?|weekdays?|during the week|the week|midweek)"
                       r"|(?:more|better|busier) (?:on|at) (?:the )?weekends?"))
    if not parted and not weekday and (h := take(r"(?:on |at |over )?(?:the )?(weekends|weekdays|during the week|midweek)")):
        weekday = "Weekend" if h[1] == "weekends" else "Weekday"
    clock = r"(noon|midday|midnight|lunch(?:time)?|(\d{1,2})(?::?00)? ?(am|pm|o'clock)?)"

    def at(g, part):
        if g.startswith(("noon", "midday", "lunch")):
            return 12
        x = int(re.match(r"\d+", g)[0]) if g[0].isdigit() else 24
        return x + 12 if part == "pm" and x < 12 else 0 if part == "am" and x == 12 else x + 12 if not part and 1 <= x <= 7 else x
    if h := take(r"(?:in the |this |during the |every |each )?(morning|afternoon|evening)s?"):
        hours = {"m": (0, 12), "a": (12, 17), "e": (17, 24)}[h[1][0]]
        if h[0].startswith("this "):
            text = f" today{text}"
    elif shop.has("hour") and (h := take(rf"(before|after|until|from) {clock}(?= |$)(?! (?:{'|'.join(MONTHS)}|days?|weeks?|months?))")):
        x = at(h[2], h[4])
        hours = (0, x) if h[1] in ("before", "until") else (x, 24)
        hours = hours if hours[0] < hours[1] <= 24 else None
    elif shop.has("hour") and (h := take(rf"(?:between|from) {clock} (?:and|to|until) (\d{{1,2}})(?::?00)? ?(am|pm)")):
        b = at(h[4], h[5])
        a = at(h[1], h[3] or (h[5] if at(h[1], h[5]) < b else "am"))
        hours = (a, b) if a < b else None
    BASKET = r"\baverage (?:sale|order|basket|transaction|ticket|receipt|purchase|bill|payment|booking|invoice|job)\b"
    if per is None and (h := take(r"(?:an |on an |in an |for an )?(?:average|avg|typical|mean) (?:\w+ )?(?:per|for each|by) (?:customer|client)")):
        per = "customer"
    if per is None and (h := take(r"(?:in |on |for )?an? (?:average|typical|normal|usual) (day|week|month)|average (daily|weekly|monthly)")):
        per = h[1] or {"daily": "day", "weekly": "week", "monthly": "month"}[h[2]]
    if per is None and re.search(r" (?:average|avg|on average|typically|usually|normally) ", text) and not re.search(BASKET, text) and (
            h := take(r"(?:per|a|each|every|by) (day of the week|weekday|day|week|month)")):
        per = "day" if "week" in h[1] and "day" in h[1] else h[1]
        if h[1] in ("day of the week", "weekday"):
            text = f" by weekday{text}"
        take("on average|average|avg|typically|usually|normally")
    if per is None and re.search(r" how (?:much|many) ", text) and (h := take(r"a (day|week|month)")):
        per = h[1]
    if per:
        take("on average|average|avg|typically|usually|normally")
    share = bool(take(r"(?:what |which )?(?:percentage|percent|%|share|proportion|fraction) of (?:my |our |the |all |total )*(?:sales|revenue|takings|turnover|income|money|orders)"
                      r"(?: (?:is|are|was|were|comes?|came|did|do|does))?(?: from| made up of| on| by)?"))
    period, against = _periods(take, text_of=lambda: text, today=today, model=model)
    leads = r"excluding|excl|except for|except|without|not including|not counting|apart from|other than|ignoring|leaving out|minus"
    while h := re.search(rf" (?:{leads})(?= \S)", text):
        # What is left out has to follow at once, and "cash and card" is two of them.
        before, after = text[:h.start()] + " ", re.sub(r"^ (?:the|any|all|my|our) ", " ", text[h.end():])
        while True:
            piece = f" {re.split(r' (?:and|or|in|on|for|by|last|this|from|since|per|between|during|at|to|vs|with) ', after)[0].strip()} "
            got = next(((k, v[0]) for loose in (False, True) for k in ("item", "category", "customer", "staff", "payment", "place")
                        if shop.part(k) and (v := _named(con, model, shop, k, piece, loose)) and piece.removesuffix("sales ") == v[1]), None)
            if not got:
                return None
            without[got[0]] = MANY.join(filter(None, (without.get(got[0]), got[1])))
            after = " " + after[len(piece):]
            if not (more := re.match(r" (?:and|or)(?= \S)", after)):
                break
            after = after[more.end():]
        text = re.sub(r"\s+", " ", f"{before}{after} ")
    if h := take(r"(?:which |what |how many |list |show me )?(?:orders|invoices|transactions|receipts|tickets)(?: (?:were|are|was|of|worth|for|that were))* (?:over|above|more than|bigger than|at least) "
                 r"[£$€]?(\d[\d,]*(?:\.\d+)?)(?: pounds| dollars| euros)?"):
        period, _ = (period, None) if period else _periods(take, text_of=now, today=today, model=model)
        return Report(kind="largest", period=period, over=float(h[1].replace(",", "")), limit=1000) if shop.has("sales") and not _left(text) else None
    if h := take(rf"(?:the |my |our )?(?:{number} )?(largest|biggest|highest|smallest|lowest)(?: {number})?(?: value)? (?:single )?(?:sales?|orders?|receipts?|transactions?|invoices?|jobs?|bookings?|bills?|purchases?|expenses?)"
                 r"(?: ever| made)?"):
        if _left(text) or not shop.has("sales"):
            return None
        return Report(kind="largest", period=period, lowest=h[2] in ("smallest", "lowest"), limit=n(h[1] or h[3]) if h[1] or h[3] else 10)
    limit, lowest, by = None, False, None
    if weekday:
        where["weekday"] = weekday
    if h := take(rf"(top|best|bottom|worst|lowest|highest|biggest|first) {number}"):
        limit, lowest = n(h[2]), h[1] in ("bottom", "worst", "lowest")
    text = re.sub(r" (?:what|which) (time|time of day|hour|day|month) (?:are|were|is|was) (?:we|i|it|the shop) (?:the )?(busiest|quietest|slowest) ", r" \2 \1 ", text)
    text = re.sub(r" (busiest|quietest|slowest) time (?!of )", r" \1 time of day ", text)
    if h := take(r"(?:busiest|best|strongest|quietest|slowest|worst|which|what) (single day|day of the week|weekday|hour|time of day|day|week|month|quarter|year)"
                 r"(?: (?:is|was|do|did|were|are|had|has) (?:the |my |our |we )?(?:most |least |usually )?(?:busiest|best|highest|quietest|slowest|worst)?)?"):
        unit = {"day of the week": "weekday", "time of day": "hour"}.get(h[1], h[1])
        lowest = bool(re.search(r"quietest|slowest|worst|least", h[0]))
        if not re.search(r"busiest|best|strongest|quietest|slowest|worst|highest|most|least", h[0]):
            return None
        if unit == "single day":
            unit = "day"
        elif unit == "day" and not period:
            unit = "weekday"
        by, limit = unit, limit or (7 if unit == "weekday" else 24 if unit == "hour" else 10)
    if by is None and take(r"(?:broken down |split )?(?:by|per|for each|each) (?:day of (?:the )?week|weekday)"):
        by = "weekday"
    if h := take(r"(?:broken down |split |grouped )?(?:by|per|each|every|for each|across) (day|week|month|quarter|year)|(daily|weekly|monthly|quarterly|yearly)"
                 r"|(over time|trend)"):
        by = by or h[1] or (dict(daily="day", weekly="week", monthly="month", quarterly="quarter", yearly="year").get(h[2])) or "month"
    for what, pattern in BY_WORDS.items():
        if by is None and take(rf"(?:broken down |split |grouped )?(?:by|per|each|for each|every|across)(?: the| each| my| our)? (?:{pattern})"):
            by = what
    if two_days and by is None:
        by = "weekday"
    if parted and by is None:
        by = "weekpart"
    # Any other column of the list, by its own name: "by state", "which channel".
    named, asked, visits_ = None, False, None
    for c in model.table(shop.table).columns:  # "How many dogs did I do last week", where 'Dog' is a column
        if c.kind is Kind.text and len(words(c.name)) == 1 and not any(x.column == c.name for x in shop.parts.values()) and take(
                rf"how many {re.escape(plural(singular(c.name)))} (?:did|have|do|does) (?:we|i) (?:do|done|see|seen|have|had|get|treat|treated|serve|served|groom|groomed|clean|cleaned|fix|fixed|wash|washed|walk|walked)"):
            text, visits_ = f" how many sales{text}", f"Each visit counts, so one {singular(c.name)} that came twice counts twice."
    if by is None and not limit:
        linked = [(x.to_table, c) for x in model.relationships if x.table == shop.table for c in model.table(x.to_table).columns]
        for far, c in [("", c) for c in model.table(shop.table).columns] + linked:
            ws = words(c.name)
            if c.kind is not Kind.text or c.name == shop.date or not ws or ws[-1] in ("id", "no", "number", "ref", *(() if set(ws) & {"discount", "coupon", "promo", "voucher"} else ("code",)), "email", "phone", "notes", "url", "time") or ws[-1] in FILL - {"type"}:
                continue
            same = next((k for k, x in shop.parts.items() if (x.table, x.column) == (far or shop.table, c.name)), None)
            if same not in (None, "place", "currency"):
                continue
            last = singular(ws[-1])
            also = {"province": ("state", "region"), "region": ("state", "county"), "zip": ("zipcode",)}.get(last, ())
            forms = "|".join(dict.fromkeys(re.escape(x) for w in (" ".join(ws), " ".join([*ws[:-1], last]), ws[-1], last, *also) for x in (w, plural(w))))
            if h := take(rf"(?:broken down |split |grouped )?(?:by|per|each|for each|across|which|what|in which|from which|to which|from what)(?: of)?(?: the| my| our)? (?:{forms})"):
                by, named, asked = same or "category", None if same else f"{far}.{c.name}" if far else c.name, True
                take(r"(?<!how many )(?<!number of )(?:do |did |have |are |is )?(?:we |i |they |it )?(?:sell|sold|ship|deliver|buys?|bought|orders?|ordered|spends?|spent|brings?(?: in)?|makes?|come|from)(?: me| us)?(?: (?:to|from|in|the))*(?: most| more)?(?: money| sales)?|(?:the )?most(?: money| sales)?")
                break
    if by == "place" and take(r"(?:do|did|have) (?:we|i|you) (?:sell|sold|ship|shipped|deliver|delivered)(?: to| in)?"):
        asked = True
    then = None
    if by:
        if h := take(r"(?:and|by|per|then|in|for) (?:by |per |then |each |for each )*(day|week|month|quarter|year)"):
            then = h[1]
        for what, pattern in BY_WORDS.items():
            if then is None and what != by and take(rf"(?:and|by|per|then) (?:by |per |then |each |for each )*(?:{pattern})"):
                then = what
        if h := then is None and re.search(rf" ({'|'.join(TIME)}) {by} ", text):
            then = h[1]
    measure = None
    if take(r"(?:how many|number of|count of) (?:refunds|returns|credit notes)(?: (?:were there|did we (?:give|have|do)|have we (?:given|had)))?"):
        measure = "refunded"
    elif take(r"how many (?:different |distinct |unique |types of |kinds of )?(?:products|items|things|services) (?:do (?:we|i) (?:have|sell|offer|stock|do)|are there|have we got)"
              r"|(?:how many|number of) (?:different|distinct|unique|types of|kinds of) (?:products|items|things|services)"):
        measure = "products"
    elif take(r"(?:how many |average |number of )?(?:items?|products?|units?|things?) (?:per|in an?|in each|in the average|for each) (?:average )?(?:order|sale|basket|receipt|transaction|ticket|customer)"):
        measure = "pieces"
    elif take(r"(?:how many |number of |any |our |the |who are (?:my |our |the )?|list (?:my |our )?)*new (?:customers?|clients?|buyers?)(?: (?:did we get|have we (?:had|got)|came in|joined))?"):
        take("did we (?:get|have)|came|who|are")
        return Report(kind="new", measure="customers", period=period) if shop.has("customer") and not _left(text) and not where and not against else None
    elif take(r"(?:total )?(?:refunds?|refunded|money back|returns|credit notes?)(?: (?:given|made|amount|total))?"):
        take(r"give back|given back|give|given")
        measure = "refunds"
    elif take(r"(?:average|avg|mean|typical) (?:sale|order|basket|transaction|spend|ticket|receipt|purchase|bill|payment|booking|invoice|job)(?: (?:value|size|amount|total))?(?: per (?:sale|order|customer visit|visit|transaction))?|average basket|basket size"):
        measure = "basket"
    elif take(r"(?:gross |net )?(?:profit margins?|margins?|profits?|profitable|markup)(?: made| percentage| percent| %)?"):
        measure = "margin"
    elif take(r"(?:total )?(?:vat|sales tax|tax|tva|gst)(?: (?:collected|charged|amount|total))?"):
        while take("charge|collect|pay|owe|due|need|sales|invoices"):
            pass
        measure = "tax"
    elif take(r"(?:how many|number of|count of) (?:sales|orders|transactions|receipts|tickets|purchases|invoices|jobs|bookings|appointments|visits|sessions|expenses)(?: did (?:i|we) (?:send|do|get|take|have))?"):
        measure = "orders"
    elif take(r"how many (?:units|items|pieces|products)(?: (?:sold|did we sell|have we sold))?|units(?: sold)?|quantity(?: sold)?|qty(?: sold)?|volume"):
        measure = "quantity"
    elif shop.parts.get("quantity") and singular(words(shop.parts["quantity"].column)[-1]) not in ("quantity", "qty", "unit", "count", "piece") and take(
            rf"(?:how many|number of|total|how much) {re.escape(words(shop.parts['quantity'].column)[-1])}"):
        measure = "quantity"  # "How many hours", where the quantity is hours
    elif take(r"(?:how many|number of|count of)(?: (?:different|unique|separate|individual))? (?:customers|clients|buyers|people|members|guests|patients|students|shoppers)"):
        measure = "customers"
    named = named or (region and region[0] or None)
    if region and by == "category" or region and region[0] and "category" in (by, then):
        return None
    visits = measure is None and "customer" in shop.parts and take(r"how (?:many times|often) (?:has|have|did|does|do|is|was)")
    many = bool(take("how many|(?:the )?number of")) if measure is None else False
    both = False
    # A name from the data: an item, a customer, a member of staff.
    for loose in (False, True):
        for what in ("item", "customer", "staff", "payment", "category", "place"):
            if shop.part(what) and what not in where and (v := _named(con, model, shop, what, text, loose)):
                if (by is None or by in TIME and then is None) and not loose and re.search(r" (?:and|or|vs|versus|against|compared (?:to|with)) ", text) and (
                        w := _named(con, model, shop, what, text.replace(v[1], " ", 1), False)
                        or _named(con, model, shop, what, text.replace(v[1], " ", 1), True)):
                    # "Cash or card": both, side by side.
                    where[what] = MANY.join((v[0], w[0]))
                    text = re.sub(r"\s+", " ", text.replace(v[1], " ", 1).replace(w[1], " ", 1))
                    take(r"and|or|vs|versus|against|compared (?:to|with)")
                    take(r"(?:which|who|what)(?: one)? (?:is|was|does|did|do|sells|sold|takes|took|sell|brings in|makes)? ?(?:we |i )?(?:sell |take |make )?(?:the )?(?:more|most|better|best|bigger|higher|busier)(?: of| money)?|(?:do|does|did) (?:people|customers|they|clients) (?:use|pay (?:with|by|in)|prefer|buy|order|like)(?: (?:the )?(?:more|most))?(?: often)?")
                    by, then, both = by or what, what if by else None, True
                    continue
                where[what] = v[0]
                text = re.sub(r"\s+", " ", text.replace(v[1], " ", 1))
                take(rf"(?:{BY_WORDS[what]})")
    if region:
        where["category" if region[0] else "place"] = region[1]
    if visits:
        while take(r"come in|come|came|been|in|visit|visited|bought|buy|order|ordered|here|us|we|seen"):
            pass
        measure = "orders" if where.get("customer") else "quantity" if where.get("item") else None
        if not measure:
            return None
        take("sell|sold")
    best = take(r"(?:the )?(?:best|top|most popular|most|highest|biggest)(?: selling| sellers?| sold| performing)?|best ?sellers?|favou?rites?")
    worst = None if best else take(r"(?:the )?(?:worst|least popular|least|slowest|poorest|lowest)(?: selling| sellers?| performing| moving)?|worst ?sellers?")
    selling = bool((best or worst) and re.search(r"sell|popular|moving", (best or worst)[0]))
    ranked = limit is not None or best or worst
    if ranked and by is None and re.search(r" who ", text) and take(r"served|serves|sold|sell|sells|took|made|takes"):
        if not shop.has("staff"):
            return None
        by = "staff"
        take("who")
    if ranked:
        take(r"(?:make|makes|made|bring|brings|brought|earn|earns) (?:in )?(?=money|sales)|money")
    if ranked and by is None:
        for what, pattern in BY_WORDS.items():
            if what not in ("weekday", "hour") and take(pattern.removesuffix("|who")):
                by = what
                break
        else:
            by = "customer" if take("who") else None
            if by is None and (selling or many is False and re.search(r"\bsell|sold|buy\b", text) or limit and {"item", "category"} & set(where)):
                by = "item"
        if by is None:
            return None
        limit = limit or 10
        lowest = lowest or bool(worst)
        take(r"by(?= (?:revenue|sales|value|takings|turnover|income|money) )")
        if measure in ("quantity", "margin", "orders"):
            take(r"by")
    if ranked and measure is None and take(r"(?:for|by|in) (?:the )?(?:number of )?(?:orders|bookings|transactions|jobs|appointments)|(?:number of )?(?:orders|bookings|transactions|appointments)(?= $)"):
        measure = "orders"
    if ranked and measure is None and (h := take(r"by (?:quantity|units|volume|number sold|profit|margin)")):
        measure = "margin" if re.search("profit|margin", h[0]) else "quantity"
    if by == "item" and measure is None and (selling and re.search(r"popular", (best or worst)[0])):
        measure = "quantity" if shop.has("quantity") else "orders"
    money = take(rf"(?:total |overall |gross |net )?(?:{MONEY_WORDS})(?: (?:value|amount|total|figures?))?")
    if where.get("item") and by is None and re.search(r"^ (?:which customers?|who|which clients?|which people|who has|who have|list (?:the )?customers who) .*\b(?:buys?|bought|orders?|ordered|purchased?|had|has|spends?)\b", text):
        if not shop.has("customer"):
            return None
        take(BY_WORDS["customer"])
        by, measure = "customer", "quantity" if shop.has("quantity") else "orders"
        take("which|who")
    bought = re.search(r"\b(buy|bought|order(?:ed)?|purchase[ds]?)\b", text)
    if where.get("item") and by is None and measure is None and not money and not re.search(r" (?:how much|sales|money|worth|made|make) ", question.lower() + " ") and re.search(
            r" sold (?!for )", text) and shop.has("quantity"):
        measure = "quantity"  # "Flat whites sold on Saturdays"
    if where.get("customer") and bought and not re.search(r"\bhow much\b", question.lower()) and by is None and "item" not in where and not many and measure is None:
        by = "item"  # "what did Alice buy"
    if many and measure is None and where.get("item") and not shop.has("quantity"):
        take("sales?|orders?|jobs?|bookings?|appointments?")
        measure = "orders"  # nothing says how many pieces, so sales are counted
    if many and measure is None:
        if where.get("item") or re.search(r"\b(sell|sold)\b", text):
            measure = "quantity"
        else:
            return None  # "how many customers" is for the general reader
    if re.search(r" paid | received | came | come in | collected ", text) and shop.invoices and shop.invoices["table"] == shop.table:
        raise Stop("refuse", "This list says what was charged and whether it was paid, not when the money came in. Ask for sales, or for what is unpaid.")
    moved = re.search(r"\b(take|took|taken|taking|make|made|earn(?:ed)?|sell|sold|spend|spent|paid|bring|bringing|making|brought|buy|bought|purchased)\b", text)
    moved = moved or asked or re.search(r" (?:code|coupon|voucher|promo|promotion) ", text)
    take("paid")
    if measure is None and (period or where and " total " in text) and not many and not re.search(r" how many ", text) and not _left(text):
        measure = "sales"  # "What's the total since January?", "Year to date?"
    if measure is None:
        if not (money or moved or ranked or against or both or share or per or by and (where or per) or parted or without or hours):
            return None
        measure = "sales"
    if before_tax and measure != "sales":
        return None
    measure = "net" if before_tax else measure
    take("total")
    # A second thing to split by must not be swallowed, so only words for what was already understood go.
    known = "|".join(["money", "sales?", *(["orders?"] if measure == "orders" else []), *(BY_WORDS[k] for k in (by, *where) if k in BY_WORDS)])
    while take(known):
        pass
    if by and re.search(r" (and|by|per|or) ", text):
        return None
    if _left(text) and named is None and "category" not in (by, then, *where, *without) and (found := _elsewhere(con, model, shop, _left(text))):
        named, where["category"], word = found
        text = re.sub(r"\s+", " ", text.replace(f" {word} ", " ", 1))
        about = set(words(named))
        off = next((c.name for c in model.table(shop.table).columns if c.kind is Kind.number and {"discount", "coupon"} & set(words(c.name)) and "shipping" not in words(c.name)), None)
        if about & {"code", "coupon", "discount", "voucher", "promo", "promotion"} and off and re.search(r" (?:cost|costs|take off|taken off|off|give|given|worth|save|discount|lose|lost) ", question.lower() + " "):
            column = off
        take(r"code|coupon|voucher|discount|promo|promotion")
        take(r"used|redeemed|use|with")
        take(r"cost|costs|take|taken|give|given|lose|lost|save|saved")
        for w in about | {plural(x) for x in about}:
            take(re.escape(w))
    if where.get("item") and not where["item"].startswith("~") and MANY not in where["item"]:
        # "Pepperoni pizzas": the second word only says what kind of thing the first one is.
        for w in _left(text):
            kinds = [c.name for c in model.table(shop.table).columns if c.kind is Kind.text and {"group", "category", "type", "department"} & set(words(c.name))]
            if kinds and con.execute(f"SELECT count(*) FROM {_from(shop)} AS s WHERE trim(s.{_q(shop.part('item').column)}) = {_s(where['item'])} AND ("
                                     + " OR ".join(f"lower(trim(s.{_q(c)})) IN ({_s(w)}, {_s(singular(w))})" for c in kinds) + ")").fetchone()[0]:
                text = text.replace(f" {w} ", " ", 1)
    shop.missed = _left(text)
    if shop.missed:
        if set(shop.missed) & {"stock", "inventory"} and re.search(r" (?:left|have|stock levels?|in stock|remaining) ", question.lower() + " "):
            raise Stop("refuse", "This data says what was sold, not what is left on the shelf, so I can't tell your stock.")
        if set(shop.missed) & {"expenses", "expense", "rent", "wages", "suppliers", "supplier", "stock", "costs", "bills"}:
            raise Stop("refuse", "This data holds your sales, not what you spend, so I can't answer that. A list of expenses can be added under Your data.")
        return None
    if any(not shop.has(k) and not (named and k == "category") for k in where):
        return None
    if not shop.has(measure) or by and not shop.has(by) and not named:
        if not without and (measure in ("margin", "tax") or by in ("customer", "item", "staff", "payment", "hour")):
            return Report(kind="split" if by else "figure", measure=measure, by=by, where=where, named=named)  # says what is missing
        return None
    if column and measure != "sales":
        return None
    if named and shop.has("category") and "category" in shop.parts and shop.parts["category"].column != named and by != "category" and "category" not in where:
        return None
    if then and (by == then or share or per or against or ranked or parted or measure in ("pieces", "products") and not shop.has(measure)):
        return None
    extra = dict(without=without, hours=hours, named=named) | (dict(then=then) if then else {})
    if share:
        return Report(kind="share", measure=measure, period=period, where=where, **extra) if where and not by and not against and measure in (
            "sales", "quantity", "orders") else None
    if visits_:
        extra["note"] = visits_
    if per == "customer" and not shop.has("customer") and shop.has("orders") and "receipt" in shop.parts and measure == "sales" and not against and not by:
        per, measure = None, "basket"
        extra["note"] = "Your data doesn't say who bought, so each sale counts as one customer."
    if per:
        if against or by not in (None, "weekday") or by and per != "day" or measure not in ("sales", "quantity", "orders", "tax", "refunds", "margin", "net"):
            return None
        return Report(kind="split" if by else "figure", measure=measure, by=by, period=period, where=where, column=column, per=per, **extra)
    if against and not by:
        return Report(kind="figure", measure=measure, period=period, against=against, where=where, column=column, **extra)
    if against:
        return None
    return Report(kind="split" if by else "figure", measure=measure, by=by, period=period, where=where, lowest=lowest,
                  limit=limit if by else None, column=column, **extra)


def _left(text: str) -> list[str]:
    return [w for w in text.split() if w.strip("'-.") and w not in FILL and singular(w) not in FILL]


def _named(con, model, shop: Shop, what: str, text: str, loose: bool) -> tuple[str, str] | None:
    """The longest name from the data that appears in the question: (as stored, as typed)."""
    p = shop.part(what)
    if loose:
        return _word_of(con, p, text) if what == "item" else _person(con, p, text) if what in ("customer", "staff") else None
    found = []
    # The list is read here, on this computer. It is never sent anywhere.
    for (v,) in con.execute(f"SELECT DISTINCT {_q(p.column)} FROM {_q(p.table)} WHERE {_q(p.column)} IS NOT NULL LIMIT 100000").fetchall():
        name = re.sub(r"\s+", " ", re.sub(r" [-–—/&+.'*]+ ", " ", re.sub(r"[?!,;:\"()]", " ", _bare(v)))).strip()
        if len(name) < 2 or name in FILL and what != "payment":
            continue
        for form in name_forms(name):
            if f" {form} " in text:
                found.append((len(form), str(v).strip(), f" {form} "))
    return max(found)[1:] if found else None


REGIONS = dict(zip("""alabama alaska arizona arkansas california colorado connecticut delaware florida georgia hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland
 massachusetts michigan minnesota mississippi missouri montana nebraska nevada new_hampshire new_jersey new_mexico new_york north_carolina north_dakota ohio oklahoma oregon pennsylvania
 rhode_island south_carolina south_dakota tennessee texas utah vermont virginia washington west_virginia wisconsin wyoming ontario quebec british_columbia alberta canada france germany spain
 italy ireland netherlands belgium australia united_states america usa us united_kingdom uk britain switzerland sweden norway denmark portugal austria japan new_zealand""".replace("_", "-").split(),
    """AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY ON QC BC AB CA FR DE ES
 IT IE NL BE AU US US US US GB GB GB CH SE NO DK PT AT JP NZ""".split(), strict=True))
ALIKE = {"US": "united states", "GB": "united kingdom"}


def _region(con, model, shop: Shop, text: str) -> tuple[str | None, str, str] | None:
    """ "Texas" for 'TX': (column or None for the place, value, as typed)."""
    asked = None
    for name, code in REGIONS.items():
        name = name.replace("-", " ")
        if f" {name} " not in text or name == "us" and not re.search(r" (?:the|to|in|from) us ", text):
            continue
        for c in model.table(shop.table).columns:
            ws = set(words(c.name))
            country = "country" in ws
            if c.kind is not Kind.text or not (country or ws & {"state", "province", "region"}) or country != (list(REGIONS).index(name.replace(" ", "-")) >= 54):
                continue
            found = con.execute(f"SELECT min({_q(c.name)}) FROM {_from(shop)} AS s WHERE lower(trim({_q(c.name)})) IN (?, ?, ?)", [name, code.lower(), ALIKE.get(code, name)]).fetchone()[0]
            asked = asked or name
            if found:
                place = shop.parts.get("place")
                return None if place and place.column == c.name and place.table == shop.table else c.name, str(found).strip(), name
    if asked:
        raise Stop("refuse", f"There are no sales for {asked.title()} in this data.")
    return None


def _pair(con, model, shop: Shop, text: str) -> tuple[str, str, str] | None:
    """ "Product sales compared to services": two values of one column side by side, where the column has no part of its own."""
    if not re.search(r" (?:compared (?:to|with)|vs|versus|against|or|than) ", text):
        return None
    known = {p.column for k, p in shop.parts.items() if p.table == shop.table and k != "type"}
    for c in model.table(shop.table).columns:
        if c.kind is not Kind.text or c.name in known or re.search(KEYLIKE, c.name):
            continue
        found = con.execute(f"SELECT DISTINCT trim({_q(c.name)}) FROM {_from(shop)} AS s WHERE {_q(c.name)} IS NOT NULL LIMIT 13").fetchall()
        if not 2 <= len(found) <= 12:
            continue
        rest, hits = text, []
        for (v,) in found:
            form = next((f for f in sorted({_plain(_bare(v)), plural(_plain(_bare(v)))}, key=len, reverse=True) if len(f) > 2 and f" {f} " in rest), None)
            if form:
                rest = rest.replace(f" {form} ", " ", 1)
                hits.append(str(v))
        if len(hits) == 2:
            return c.name, MANY.join(hits), rest
    return None


def _elsewhere(con, model, shop: Shop, left: list[str]) -> tuple[str, str, str] | None:
    """A word that is a value in a column Tally has no part for, such as a discount code or a sales channel: (column, value, word)."""
    known = {p.column for k, p in shop.parts.items() if p.table == shop.table and k != "type"}
    cols = [c.name for c in model.table(shop.table).columns if c.kind is Kind.text and c.name not in known and not re.search(r"(^|_)(notes?|address\d?|phone|zip|url)($|_)", c.name)]
    for w in left:
        if len(w) < 3 or not cols:
            continue
        hits = con.execute(" UNION ALL ".join(f"SELECT {_s(c)}, min({_q(c)}) FROM {_from(shop)} AS s WHERE lower(trim({_q(c)})) IN ({_s(w)}, {_s(singular(w))}) HAVING count(*) > 0" for c in cols)).fetchall()
        if hits:
            return hits[0][0], str(hits[0][1]).strip(), w
    return None


def _plain(v) -> str:
    return re.sub(r"\s+", " ", str(v).strip()).lower()


def _word_of(con, p: Part, text: str) -> tuple[str, str] | None:
    """ "mugs" for "Ceramic Mug", when only one product has that word. "Lavender candles" for "Lavender Soy Candle"."""
    said = text.split()
    for size in (4, 3, 2):
        for i in range(len(said) - size + 1):
            run_ = said[i:i + size]
            if any(len(w) < 3 or w in FILL or re.fullmatch(MONEY_WORDS, w) for w in run_):
                continue
            hits = {_plain(v): str(v).strip() for (v,) in con.execute(
                f"SELECT DISTINCT {_q(p.column)} FROM {_q(p.table)} WHERE " + " AND ".join(f"regexp_matches(strip_accents(lower({_q(p.column)})), ?)" for _ in run_) + " LIMIT 5",
                [rf"\b{re.escape(singular(w))}(e?s)?\b" for w in run_]).fetchall()}
            if hits:
                return next(iter(hits.values())) if len(hits) == 1 else f"~{' '.join(run_)}", f" {' '.join(run_)} "
    for w in text.split():
        if len(w) < 3 or w in FILL or re.fullmatch(MONEY_WORDS, w) or any(re.fullmatch(x, w) for x in BY_WORDS.values()):
            continue
        hits = {re.sub(r"\s+", " ", str(v).strip()).lower(): str(v).strip() for (v,) in con.execute(
            f"SELECT DISTINCT {_q(p.column)} FROM {_q(p.table)} WHERE regexp_matches(lower({_q(p.column)}), ?) LIMIT 50",
            [rf"\b{re.escape(singular(w))}(e?s)?\b"]).fetchall()}
        if len(hits) == 1:
            return next(iter(hits.values())), f" {w} "
        if hits:  # "candles" is all of them, and the answer says so
            return f"~{w}", f" {w} "
    return None


def _person(con, p: Part, text: str) -> tuple[str, str] | None:
    """ "Cara" for "Cara Diaz", "Harbor View" for "Harbor View Apartments". With two Caras, ask which."""
    said = text.split()
    for size in (4, 3, 2, 1):
        for i in range(len(said) - size + 1):
            run_ = said[i:i + size]
            w = " ".join(run_)
            # Any word may be part of a longer name, but on its own it must be one that means nothing else here.
            if size == 1 and (len(w) < 3 or w in FILL or not w.isalnum() or w.isdigit() or any(re.fullmatch(x, w) for x in (MONEY_WORDS, *BY_WORDS.values()))):
                continue
            if size > 1 and all(x in FILL or len(x) < 3 for x in run_):
                continue
            hits = {_plain(v): str(v).strip() for (v,) in con.execute(
                f"SELECT DISTINCT {_q(p.column)} FROM {_q(p.table)} WHERE regexp_matches(strip_accents(lower({_q(p.column)})), ?) LIMIT 9",
                [rf"(^|[\s@(]){re.escape(w)}([\s@)]|$)"]).fetchall()}
            if len(hits) == 1:
                return next(iter(hits.values())), f" {w} "
            if hits:
                raise Stop("clarify", f"Which '{w}' do you mean?", [re.sub(rf"\b{re.escape(w)}\b", v, text.strip()) for v in sorted(hits.values())[:4]])
    return None


def _year_before(d: date) -> date:
    return d.replace(year=d.year - 1, day=28 if (d.month, d.day) == (2, 29) else d.day)


def _typed(found) -> list[date]:
    """Dates typed as 15/11/2026. One that can only be read one way settles the others; otherwise ask."""
    pairs = [(int(g[0]), int(g[1])) for g in found if g[0]]
    if any(b > 12 for _, b in pairs):
        order = "month"
    elif any(a > 12 for a, _ in pairs) or all(a == b for a, b in pairs):
        order = "day"
    else:
        a, b = pairs[0]
        raise Stop("clarify", f"Is that {a} {MONTHS[b - 1].capitalize()} or {b} {MONTHS[a - 1].capitalize()}? Type the month as a word and I can tell.")
    out = []
    for g in found:
        if g[3]:
            out.append(date(int(g[3]), int(g[4]), int(g[5])))
            continue
        y = int(g[2]) + (2000 if len(g[2]) == 2 else 0)
        out.append(date(y, int(g[1]), int(g[0])) if order == "day" else date(y, int(g[0]), int(g[1])))
    return out


def _periods(take, text_of, today: date, model) -> tuple[Period | None, Period | None]:
    lead = r"(?:in |for |during |of |on |from )?(?:the )?"
    join = r"(?:vs\.?|versus|against|compared (?:to|with)|and|with|to|or)"

    def whole(which, unit):
        a, b = so_far(today, unit)
        return Period(start=a.start, end=_next(a.start, unit)) if which == "this" else Period(start=b.start, end=a.start)
    if h := take(r"(?:compare )?(?:in |for )?(?:the )?this (week|month|quarter|year) vs a year ago"):
        a, _ = so_far(today, h[1])
        return a, Period(start=_year_before(a.start), end=_year_before(a.end))
    if h := take(rf"{lead}(?:q([1-4])|(first|second|third|fourth) quarter)(?: (?:of )?((?:19|20)\d\d|this year|last year))?"):
        q = int(h[1]) if h[1] else ("first", "second", "third", "fourth").index(h[2]) + 1
        y = today.year if not h[3] or h[3] == "this year" else today.year - 1 if h[3] == "last year" else int(h[3])
        if not h[3] and date(y, q * 3 - 2, 1) > today:
            y -= 1
        start = date(y, q * 3 - 2, 1)
        return Period(start=start, end=_next(start, "quarter")), None
    typed = r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d\d)|(\d{4})-(\d\d)-(\d\d)"
    if found := [x for x in re.finditer(rf"(?<= )(?:{typed})(?= )", text_of())]:
        if len(found) > 2:
            return None, None
        try:
            days = _typed([x.groups() for x in found])
        except ValueError:
            raise Stop("clarify", "One of those dates doesn't exist. Which period do you mean?") from None
        if len(found) == 2:
            take(rf"(?:from |between |for )?{re.escape(found[0][0])} (?:to|and|until|till) {re.escape(found[1][0])}")
            return Period(start=min(days), end=max(days) + timedelta(days=1)), None
        h = take(rf"(since|after|before|until|on|for)? ?{re.escape(found[0][0])}")
        d, one = days[0], timedelta(days=1)
        return {"since": Period(start=d, end=today + one), "after": Period(start=d + one, end=today + one), "before": Period(start=date(1900, 1, 1), end=d),
                "until": Period(start=date(1900, 1, 1), end=d + one)}.get(h[1], Period(start=d, end=d + one)), None
    if h := take(rf"(?:compare )?{lead}this (week|month|quarter|year) {join} (?:the )?(?:last|previous|prior)(?: \1| one)?"):
        return so_far(today, h[1])
    if take(rf"(?:compare )?{lead}today {join} yesterday"):
        d = timedelta(days=1)
        return Period(start=today, end=today + d), Period(start=today - d, end=today)
    if h := take(rf"(?:compare )?{lead}((?:19|20)\d\d) {join} ((?:19|20)\d\d)"):
        if not re.search(r" and ", h[0]) or re.search(r"compar", h[0]):
            a, b = sorted((int(h[1]), int(h[2])))
            return tuple(Period(start=date(y, 1, 1), end=date(y + 1, 1, 1)) for y in (b, a))
        a, b = sorted((int(h[1]), int(h[2])))
        if b - a > 1:
            raise Stop("clarify", f"Do you mean {a} and {b} compared, or everything from {a} to {b}?")
        return Period(start=date(a, 1, 1), end=date(b + 1, 1, 1)), None
    named = rf"({'|'.join(MONTHS)})(?: ((?:19|20)\d\d))?"

    def recent(name, year):
        m = MONTHS.index(name) + 1
        return month_of(date(int(year) if year else today.year if m <= today.month else today.year - 1, m, 1))
    if h := take(rf"(?:compare )?{lead}{named} (?:vs\.?|versus|against|compared (?:to|with)) {named}|compare {lead}{named} (?:and|with|to) {named}"):
        g = [x for x in (h.groups()[:4] if h[1] else h.groups()[4:])]
        a, b = recent(g[0], g[1] or g[3]), recent(g[2], g[3])
        return (a, b) if a.start > b.start else (b, a)
    if h := take(rf"(?:from |between |for |in |during )?{named} to {named}(?: sales)? (?:or|vs|versus|against|and|than|compared (?:to|with)) (?:in |from )?{named} to {named}"):
        ends = [recent(h[i], h[i + 1]) for i in (1, 3, 5, 7)]
        return Period(start=ends[2].start, end=ends[3].end), Period(start=ends[0].start, end=ends[1].end)
    if h := take(rf"(?:from |between |for |in |during )?(?:the )?{named}(?: up)? (?:to|until|till|through|thru|-) (?:the end of )?{named}"):
        b = recent(h[3], h[4])
        a = recent(h[1], h[2] or str(b.start.year))
        if a.start > b.start and not h[2]:
            a = month_of(_year_before(a.start))
        return Period(start=a.start, end=b.end), None
    if h := take(rf"(?:in |for |during )?{named}(?: and| plus)? {named}(?:(?: and| plus)? {named})?"):
        got = sorted((recent(h[i], h[i + 1]) for i in (1, 3, 5) if h[i]), key=lambda p: p.start)
        if any(x.end != y.start for x, y in zip(got, got[1:])):
            raise Stop("clarify", "Those months don't follow each other. Ask for them one at a time, or for sales by month.")
        return Period(start=got[0].start, end=got[-1].end), None
    if h := take(rf"{lead}(first|second|last|1st|2nd) half(?: of)?(?: the)?(?: (this|last))?(?: ?(year|(?:19|20)\d\d))?"):
        y = int(h[3]) if h[3] and h[3].isdigit() else today.year - (h[2] == "last")
        return (Period(start=date(y, 1, 1), end=date(y, 7, 1)) if h[1] in ("first", "1st") else Period(start=date(y, 7, 1), end=date(y + 1, 1, 1))), None
    if h := take(rf"{lead}(first|second|third|fourth|last) week (?:of|in) {named}"):
        m = recent(h[2], h[3])
        i = {"first": 0, "second": 7, "third": 14, "fourth": 21, "last": (m.end - m.start).days - 7}[h[1]]
        return Period(start=m.start + timedelta(days=i), end=m.start + timedelta(days=i + 7)), None
    if h := take(r"(?:in |during |over |for )?(?:the |last |this )?(spring|summer|autumn|fall|winter)"):
        months = {"spring": "march to may", "summer": "june to august", "autumn": "september to november", "fall": "september to november", "winter": "december to february"}[h[1]]
        if take(re.escape(months)):
            a, b = months.split(" to ")
            return Period(start=recent(a, None).start, end=recent(b, None).end), None
        raise Stop("clarify", f"Which months do you mean by {h[1]}?", [f"sales from {months}"])
    if take(rf"(?:compare )?{lead}yesterday {join} (?:the )?day before(?: yesterday)?"):
        one = timedelta(days=1)
        return Period(start=today - one, end=today), Period(start=today - 2 * one, end=today - one)
    dated = rf"(\d{{1,2}})(?:st|nd|rd|th)? (?:of )?{named}"
    try:
        if h := take(rf"(?:on )?{dated} (?:vs|versus|against|compared (?:to|with)) (?:on )?{dated}"):
            a, b = (recent(h[i + 1], h[i + 2]).start.replace(day=int(h[i])) for i in (1, 4))
            return tuple(Period(start=x, end=x + timedelta(days=1)) for x in (a, b))
        if h := take(rf"(?:from |between )?{dated} (?:to|and|until|till) {dated}"):
            b = recent(h[5], h[6])
            a = recent(h[2], h[3] or str(b.start.year))
            return Period(start=a.start.replace(day=int(h[1])), end=b.start.replace(day=int(h[4])) + timedelta(days=1)), None
        if h := take(rf"(since|after|before|until)? ?(?:on )?(?:the )?{dated}"):
            d = recent(h[3], h[4]).start.replace(day=int(h[2]))
            after = d + timedelta(days=1)
            return {"since": Period(start=d, end=today + timedelta(days=1)), "after": Period(start=after, end=today + timedelta(days=1)),
                    "before": Period(start=date(1900, 1, 1), end=d), "until": Period(start=date(1900, 1, 1), end=after)}.get(
                h[1], Period(start=d, end=after)), None
    except ValueError:
        raise Stop("clarify", "One of those dates doesn't exist. Which period do you mean?") from None
    if take(r"since (?:we|i|the shop) (?:opened|started|began)|since (?:the )?(?:beginning|start)|(?:ever|of all time|all time|to date|so far)"):
        return None, None
    if h := take(r"(?:today|yesterday)(?: so far)?"):
        day = today - timedelta(days="yesterday" in h[0])
        return Period(start=day, end=day + timedelta(days=1)), None
    if h := take(rf"since (?:the )?(?:(?:start|beginning) of )?{named}"):
        return Period(start=recent(h[1], h[2]).start, end=today + timedelta(days=1)), None
    if h := take(rf"{lead}(this|last|previous) (week|month|quarter|year)(?: so far| to date)?"):
        return whole("this" if h[1] == "this" else "last", h[2]), None
    if h := take(rf"(?:in |over |for |during )?(?:the )?(?:last|past|previous) (\d{{1,3}}|{'|'.join(NUMBER)}) (days?|weeks?|months?|years?)"):
        k = NUMBER.get(h[1]) or int(h[1])
        end = today + timedelta(days=1)
        if h[2][0] in "dw":
            return Period(start=end - timedelta(days=k * (1 if h[2][0] == "d" else 7)), end=end), None
        first = _months_before(today, k * (12 if h[2][0] == "y" else 1))
        size = (_next(first, "month") - first).days
        return Period(start=first.replace(day=min(today.day, size)) + timedelta(days=1), end=end), None
    splits = r"\b(?:by|per|each|every|across) (?:day|week|month|quarter|year)\b|\b(?:daily|weekly|monthly|quarterly|yearly|over time|trend)\b"
    r = Reader(model, re.sub(splits, " ", text_of()), today)
    months = MONTHS
    if h := take(rf"{lead}({'|'.join(months)})(?! (?:19|20)\d\d)"):
        m = months.index(h[1]) + 1
        y = today.year if m <= today.month else today.year - 1  # the most recent one
        return month_of(date(y, m, 1)), None
    before = list(r.used)
    grain = r.dates()
    if r.filters and not grain:
        edge = {f.op: date.fromisoformat(f.values[0]) for f in r.filters}
        for i, t in enumerate(r.tokens):
            if r.used[i] and not before[i]:
                take(re.escape(t))
        return Period(start=edge.get("gte", date(1900, 1, 1)), end=edge.get("lt", today + timedelta(days=1))), None
    return None, None
