"""Made-up data to try Tally with: a messy bank, and the exports of a small shop.

No keys or foreign keys are declared anywhere: Tally has to find them.
Planted problems in `bank`:
  * 3 accounts point at customers that do not exist
  * `channel` is spelled 'ATM', 'atm' and ' ATM '
  * two different customers are both called 'Sara Haddad'
  * key names disagree (cust_id vs customer_id, branch_id vs branches.id)
  * two routes from a transaction to a branch (account's branch, customer's home branch)
  * small integer ids overlap everywhere, so value overlap alone suggests false joins
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

import duckdb


def _money(rng: random.Random, lo: float, hi: float) -> Decimal:
    return Decimal(rng.randint(int(lo * 100), int(hi * 100))) / 100


def _day(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def _load(con: duckdb.DuckDBPyConnection, ddl: str, rows: list[tuple]) -> None:
    con.execute(f"CREATE TABLE {ddl}")
    name = ddl.split("(", 1)[0].strip()
    one = "(" + ", ".join("?" * len(rows[0])) + ")"
    for i in range(0, len(rows), 500):  # one statement per 500 rows is far quicker than one each
        chunk = rows[i:i + 500]
        con.execute(f"INSERT INTO {name} VALUES {', '.join([one] * len(chunk))}", [v for r in chunk for v in r])


def build_bank(con: duckdb.DuckDBPyConnection, seed: int = 7, n_tx: int = 4000) -> None:
    rng = random.Random(seed)
    regions = [(1, "North"), (2, "South"), (3, "Coast")]
    branches = [
        (1, "Central", "Lyon", 1), (2, "Riverside", "Lyon", 1), (3, "Old Port", "Marseille", 3),
        (4, "Harbour", "Nice", 3), (5, "Station", "Toulouse", 2), (6, "Market", "Lille", 1),
    ]
    first = ["Sara", "Omar", "Lina", "Paul", "Ines", "Marc", "Nora", "Hugo", "Yara", "Adam"]
    last = ["Haddad", "Martin", "Petit", "Benali", "Roux", "Moreau", "Garcia", "Klein"]
    names = [f"{f} {n}" for f in first for n in last]
    rng.shuffle(names)
    names = [n for n in names if n != "Sara Haddad"][:76] + ["Sara Haddad", "Sara Haddad"]
    segments = ["Retail", "Business", "Private"]
    customers = [
        (100 + i, n, rng.choices(segments, [6, 3, 1])[0],
         _day(rng, date(1945, 1, 1), date(2003, 1, 1)), rng.randint(1, 6),
         _day(rng, date(2015, 1, 1), date(2025, 6, 30)))
        for i, n in enumerate(names)
    ]
    types = [("CHK", "Checking"), ("SAV", "Savings"), ("CRD", "Credit")]
    cust_ids = [c[0] for c in customers]
    accounts = []
    for i in range(130):
        accounts.append((
            i + 1, rng.choice(cust_ids), rng.randint(1, 6), rng.choice(types)[0],
            _day(rng, date(2016, 1, 1), date(2025, 9, 30)), _money(rng, 20, 40000),
            rng.choices(["active", "closed", "frozen"], [16, 3, 1])[0],
        ))
    for i, bad in zip((17, 58, 93), (901, 902, 903)):
        a = accounts[i]
        accounts[i] = (a[0], bad, *a[2:])
    cards = [
        (i + 1, rng.randint(1, 130), rng.choice(["Debit", "Gold", "Platinum"]),
         Decimal(rng.choice([500, 1000, 2000, 5000])))
        for i in range(150)
    ]
    chan = ["ATM", "atm", " ATM ", "Online", "Branch", "Mobile"]
    cats = ["Groceries", "Travel", "Utilities", "Salary", "Restaurants", None]
    tx = [
        (i + 1, rng.randint(1, 130), _day(rng, date(2024, 1, 1), date(2025, 12, 31)),
         _money(rng, 1, 1500), rng.choices(chan, [5, 2, 1, 9, 3, 8])[0],
         rng.choice(cats), _money(rng, 0, 4))
        for i in range(n_tx)
    ]
    disputes = []
    for i in range(160):
        # Some transactions are disputed more than once: the classic fan trap.
        t = tx[rng.randint(0, 99)] if i < 60 else rng.choice(tx)
        disputes.append((
            i + 1, t[0], t[2] + timedelta(days=rng.randint(1, 40)),
            rng.choice(["Fraud", "Duplicate charge", "Not received"]),
            rng.choice(["open", "won", "lost"]), t[3],
        ))
    loans = [
        (i + 1, rng.choice(cust_ids), rng.randint(1, 6), _money(rng, 1000, 90000),
         Decimal(rng.randint(150, 900)) / 100, _day(rng, date(2022, 1, 1), date(2025, 10, 31)),
         rng.choice(["Home", "Car", "Personal"]), rng.choices(["current", "late", "repaid"], [6, 2, 2])[0])
        for i in range(90)
    ]
    repay = [
        (i + 1, rng.randint(1, 90), _day(rng, date(2024, 1, 1), date(2025, 12, 31)), _money(rng, 50, 1800))
        for i in range(900)
    ]
    _load(con, "regions(region_id INT, region_name VARCHAR)", regions)
    _load(con, "branches(id INT, branch_name VARCHAR, city VARCHAR, region_id INT)", branches)
    _load(con, "customers(customer_id INT, full_name VARCHAR, segment VARCHAR, birth_date DATE,"
               " home_branch_id INT, created_on DATE)", customers)
    _load(con, "account_types(code VARCHAR, label VARCHAR)", types)
    _load(con, "accounts(account_id INT, cust_id INT, branch_id INT, type_code VARCHAR, opened_on DATE,"
               " balance DECIMAL(12,2), status VARCHAR)", accounts)
    _load(con, "cards(card_id INT, account_id INT, card_type VARCHAR, credit_limit DECIMAL(12,2))", cards)
    _load(con, "transactions(tx_id INT, account_id INT, tx_date DATE, amount DECIMAL(12,2),"
               " channel VARCHAR, merchant_category VARCHAR, fee DECIMAL(12,2))", tx)
    _load(con, "disputes(dispute_id INT, tx_id INT, opened_on DATE, reason VARCHAR, status VARCHAR,"
               " claimed_amount DECIMAL(12,2))", disputes)
    _load(con, "loans(loan_id INT, customer_id INT, branch_id INT, principal DECIMAL(12,2),"
               " interest_rate DECIMAL(5,2), start_date DATE, purpose VARCHAR, status VARCHAR)", loans)
    _load(con, "loan_payments(payment_id INT, loan_id INT, paid_on DATE, amount DECIMAL(12,2))", repay)


def shop_files(today: date, seed: int = 5) -> list[tuple[str, bytes]]:
    """Two years of a small shop's exports up to today, untidy in the usual ways."""
    rng = random.Random(seed)
    items = [("Ceramic Mug", "Kitchen", "9.50", "3.20"), ("Teapot", "Kitchen", "28.00", "11.00"), ("Linen Apron", "Kitchen", "22.00", "9.00"),
             ("Oak Board", "Kitchen", "39.00", "17.00"), ("Wool Throw", "Home", "65.00", "31.00"), ("Scented Candle", "Home", "14.00", "4.50"),
             ("Photo Frame", "Home", "12.50", "5.00"), ("Fountain Pen", "Stationery", "34.00", "15.00"),
             ("Notebook", "Stationery", "6.00", "1.80"), ("Gift Card Set", "Stationery", "8.00", "2.40")]
    people = ["Alice Morgan", "Ben Carter", "Chloe Davies", "Daniel Evans", "Emma Foster", "Farah Khan", "George Hill", "Hannah Price",
              "Ivan Novak", "Julia Reid", "The Corner Café", "Brook & Sons Ltd"]
    gone = {"Ivan Novak": 130, "Julia Reid": 200}  # days since they last came
    sales = ["Receipt No;Date;Time;Customer;Product;Qty;Line Total;Served By;Payment"]
    total, receipt, first = Decimal(0), 1000, today - timedelta(days=725)
    for d in range(726):
        day = first + timedelta(days=d)
        if day.weekday() == 6:
            continue
        busy = [2, 2, 3, 3, 4, 6][day.weekday()] + (3 if day.month in (11, 12) else 0)
        for _ in range(rng.randint(max(1, busy - 2), busy)):
            receipt += 1
            who = rng.choice([*people, "", "", "", ""])
            if (today - day).days < gone.get(who, 0):
                who = ""
            at = f"{rng.choice([9, 10, 11, 11, 12, 12, 13, 14, 15, 16, 17]):02d}:{rng.randint(0, 59):02d}"
            staff, pay = rng.choice(["Priya", "Sam", "Lewis"]), rng.choice(["Card", "Card", "Card", "Cash"])
            for name, _, price, _ in rng.sample(items, rng.choice([1, 1, 2, 3])):
                n = rng.choice([1, 1, 1, 2, 3])
                total += Decimal(price) * n
                sales.append(f"T{receipt};{day:%d/%m/%Y};{at};{who};{name};{n};£{Decimal(price) * n:,};{staff};{pay}")
    sales.append(f"TOTAL;;;;;;£{total:,};;")
    products = ["Product,Category,Cost Price", *(f"{n},{c},{cost}" for n, c, _, cost in items)]
    bills = ["Invoice No,Customer,Invoice Date,Due Date,Gross Amount,Status"]
    for k in range(60):
        day = today - timedelta(days=(59 - k) * 6 + 2)
        paid = rng.random() < 0.85 if (today - day).days > 45 else rng.random() < 0.3
        bills.append(f"INV-{1000 + k},{rng.choice(['The Corner Café', 'Brook & Sons Ltd', 'Ben Carter', 'Alice Morgan'])},{day:%d/%m/%Y},"
                     f"{day + timedelta(days=30):%d/%m/%Y},{rng.randint(80, 900)}.{rng.randint(0, 99):02d},{'Paid' if paid else 'Unpaid'}")
    return [("sales export.csv", "\r\n".join(sales).encode("cp1252")), ("products.csv", "\n".join(products).encode()),
            ("invoices.csv", "\n".join(bills).encode("utf8"))]
