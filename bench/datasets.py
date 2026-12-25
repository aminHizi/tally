"""The datasets the benchmark and the tests use, with the links a correct model should find.

The bank ships with the app as its demo, so it lives in tally/demo.py.
"""
from __future__ import annotations

import random
from datetime import date

import duckdb

from tally.demo import _day, _load, _money, build_bank  # noqa: F401

BANK_TRUTH = {
    ("branches", "region_id", "regions", "region_id"),
    ("customers", "home_branch_id", "branches", "id"),
    ("accounts", "cust_id", "customers", "customer_id"),
    ("accounts", "branch_id", "branches", "id"),
    ("accounts", "type_code", "account_types", "code"),
    ("cards", "account_id", "accounts", "account_id"),
    ("transactions", "account_id", "accounts", "account_id"),
    ("disputes", "tx_id", "transactions", "tx_id"),
    ("loans", "customer_id", "customers", "customer_id"),
    ("loans", "branch_id", "branches", "id"),
    ("loan_payments", "loan_id", "loans", "loan_id"),
}


def build_shop(con: duckdb.DuckDBPyConnection, seed: int = 11) -> None:
    """A second domain with different naming habits, to test the modeller beyond the bank."""
    rng = random.Random(seed)
    cats = [(i + 1, n) for i, n in enumerate(["Toys", "Garden", "Kitchen", "Audio"])]
    products = [(i + 1, f"Product {i+1}", rng.randint(1, 4), _money(rng, 2, 300)) for i in range(60)]
    clients = [(i + 1, f"user{i+1}@example.test", rng.choice(["FR", "DE", "ES"]),
                _day(rng, date(2022, 1, 1), date(2025, 1, 1))) for i in range(200)]
    orders = [(5000 + i, rng.randint(1, 200), _day(rng, date(2024, 1, 1), date(2025, 12, 31)),
               rng.choice(["shipped", "cancelled", "pending"])) for i in range(1500)]
    items = []
    for o in orders:
        for _ in range(rng.randint(1, 4)):
            p = rng.choice(products)
            items.append((len(items) + 1, o[0], p[0], rng.randint(1, 5), p[3]))
    refunds = [(i + 1, rng.choice(orders)[0], _money(rng, 5, 90),
                _day(rng, date(2024, 2, 1), date(2025, 12, 31))) for i in range(140)]
    _load(con, "category(id INT, title VARCHAR)", cats)
    _load(con, "product(id INT, product_name VARCHAR, category_id INT, list_price DECIMAL(10,2))", products)
    _load(con, "client(client_no INT, email VARCHAR, country VARCHAR, signup_date DATE)", clients)
    _load(con, "orders(order_no INT, client_no INT, order_date DATE, order_status VARCHAR)", orders)
    _load(con, "order_item(line_id INT, order_no INT, prod_id INT, quantity INT, unit_price DECIMAL(10,2))", items)
    _load(con, "refund(refund_id INT, order_no INT, refund_amount DECIMAL(10,2), refunded_on DATE)", refunds)


SHOP_TRUTH = {
    ("product", "category_id", "category", "id"),
    ("orders", "client_no", "client", "client_no"),
    ("order_item", "order_no", "orders", "order_no"),
    ("order_item", "prod_id", "product", "id"),
    ("refund", "order_no", "orders", "order_no"),
}
