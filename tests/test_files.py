"""Files as people really have them."""
import io
from datetime import date, datetime, time
from decimal import Decimal

import openpyxl
import pytest

from tally.files import Options, load, table_name, tidy
from tally.model import TallyError


def read(text, name="sales.csv", options=None, encoding="utf8"):
    con, done = load([(name, text.encode(encoding))], options)
    t = done.tables[0]
    cur = con.execute(f'SELECT * FROM "{t}"')
    return [d[0] for d in cur.description], cur.fetchall(), done


def excel(*sheets):
    book = openpyxl.Workbook()
    book.remove(book.active)
    for name, rows in sheets:
        ws = book.create_sheet(name)
        for r in rows:
            ws.append(r)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_titles_blank_lines_and_totals_are_not_data():
    names, rows, done = read("My Shop\nJanuary report\n\nDate,Item,Total\n13/01/2025,Tea,3\n\n14/01/2025,Mug,8.50\nTOTAL,,11.50\n")
    assert names == ["date", "item", "total"] and len(rows) == 2 and sum(r[2] for r in rows) == Decimal("11.50")
    assert {n["kind"] for n in done.notes} == {"title", "total"}


@pytest.mark.parametrize("line", ["Total,,600", ",,600\nGrand Total,,600", "Subtotal:,,600", "TOTALS,,600"])
def test_total_lines(line):
    _, rows, _ = read("item,date,amount\nTea,2025-01-13,100\nMug,2025-01-14,200\nPen,2025-01-15,300\n" + line + "\n")
    assert sum(r[2] for r in rows if r[1]) == 600


def test_a_product_called_total_is_kept():
    _, rows, _ = read("item,date,amount\nTotal,2025-01-13,100\nMug,2025-01-14,200\n")
    assert len(rows) == 2


@pytest.mark.parametrize("cells,want", [
    (["£1,234.50", "£2.00", "£0.50"], ["1234.5", "2", "0.5"]),
    (["$1,200", "$5", "$10"], ["1200", "5", "10"]),
    (["1.234,50 €", "2,00 €", "0,50 €"], ["1234.5", "2", "0.5"]),
    (["1 234,50", "2,00", "0,50"], ["1234.5", "2", "0.5"]),
    (["(5.00)", "-3.25", "7.10-"], ["-5", "-3.25", "-7.1"]),
    (["1'234.50", "CHF 2.00", "3"], ["1234.5", "2", "3"]),
    (["1,234", "2.50", "3"], ["1234", "2.5", "3"]),
])
def test_money_in_any_dress(cells, want):
    _, rows, _ = read("item;amount\n" + "".join(f"x{i};{c}\n" for i, c in enumerate(cells)))
    assert [r[1] for r in rows] == [Decimal(w) for w in want]


def test_a_cell_that_is_not_a_number_is_named_and_left_empty():
    _, rows, done = read("item,amount\n" + "".join(f"x{i},{i}\n" for i in range(20)) + "y,oops\nz,N/A\n")
    assert rows[20][1] is None and rows[21][1] is None
    note = next(n["text"] for n in done.notes if n["kind"] == "unreadable")
    assert "1 value" in note and "'oops'" in note


@pytest.mark.parametrize("days,first", [(["13/01/2025", "02/03/2025"], date(2025, 3, 2)), (["01/13/2025", "02/03/2025"], date(2025, 2, 3)),
                                        (["13.01.25", "02.03.25"], date(2025, 3, 2)), (["01/13/25", "02/03/25"], date(2025, 2, 3)), (["13 Jan 25", "2 Mar 25"], date(2025, 3, 2)), (["2025-01-13", "2025-03-02"], date(2025, 3, 2)),
                                        (["13 Jan 2025", "2 Mar 2025"], date(2025, 3, 2)), (["20250113", "20250302"], date(2025, 3, 2))])
def test_dates_are_read_from_the_whole_column(days, first):
    _, rows, done = read("item,date\n" + "".join(f"x,{d}\n" for d in days))
    assert rows[1][1] == first and not done.ambiguous_dates


def test_dates_nobody_can_tell_are_flagged_and_a_person_can_settle_them():
    text = "item,date\na,03/04/2025\nb,05/06/2025\n"
    _, rows, done = read(text)
    assert done.ambiguous_dates and rows[0][1] == date(2025, 4, 3)
    _, rows, _ = read(text, options=Options(day_first=False))
    assert rows[0][1] == date(2025, 3, 4)


def test_another_column_settles_the_order_of_the_day():
    _, rows, done = read("a,b\n03/04/2025,25/12/2025\n05/06/2025,26/12/2025\n")
    assert rows[0][0] == date(2025, 4, 3) and not done.ambiguous_dates


def test_a_thousand_or_a_bit_over_one():
    text = "item\tamount\na\t1.234\nb\t2.345\n"
    _, rows, done = read(text)
    assert done.ambiguous_numbers and rows[0][1] == Decimal("1.234") and "a bit over one" in done.notes[-1]["text"]
    _, rows, _ = read(text, options=Options(decimal_comma=True))
    assert rows[0][1] == 1234


def test_old_windows_files_and_accents():
    names, rows, _ = read("N° ticket;Désignation;Montant TTC\nT1;Café;1,50\nT2;Thé;2,50\n", encoding="cp1252")
    assert names[1:] == ["designation", "montant_ttc"] and rows[0][1] == "Café" and rows[1][2] == Decimal("2.5")


def test_codes_keep_their_zeros():
    _, rows, _ = read("sku,phone,amount\n0012,07700900123,5\n0345,07700900456,6\n")
    assert rows[0][:2] == ("0012", "07700900123")


def test_excel_keeps_its_own_types_and_skips_hidden_sheets():
    data = excel(("Orders", [["Shop"], [], ["Order", "When", "Total", "At"], ["A1", datetime(2025, 3, 4, 14, 5), 1.5, time(14, 5)],
                             ["A2", datetime(2025, 4, 3, 9, 30), 2, time(9, 30)], ["Total", None, 3.5, None]]),
                 ("Products", [["SKU", "Name"], ["01", "Tea"], ["02", "Mug"]]))
    con, done = load([("shop.xlsx", data)])
    assert done.tables == ["orders", "products"]
    assert con.execute("SELECT * FROM orders").fetchall()[0][:4] == ("A1", date(2025, 3, 4), "14:00", Decimal("1.5"))
    assert con.execute("SELECT count(*) FROM orders").fetchone()[0] == 2


def test_months_in_separate_files_become_one_table_without_rounding():
    con, done = load([("sales_2026_10.csv", b"Date,Total\n13/10/2026,5\n14/10/2026,6\n"), ("sales_2026_11.csv", b"Date,Total\n13/11/2026,5.55\n")])
    assert done.tables == ["sales"] and con.execute("SELECT sum(total) FROM sales").fetchone()[0] == Decimal("16.55")


def test_different_tables_are_not_mixed():
    _, done = load([("a.csv", b"id,name\n1,x\n2,y\n"), ("b.csv", b"id,name\n1,x\n2,y\n")])
    assert done.tables == ["a", "b"]


@pytest.mark.parametrize("name,data", [("x.pdf", b"%PDF"), ("x.xls", b"\xd0\xcf"), ("x.xlsx", b"not a zip"), ("x.csv", b""), ("x.csv", b"a,b\n")])
def test_what_cannot_be_read_says_so(name, data):
    with pytest.raises(TallyError):
        load([(name, data)])


def test_names():
    assert tidy("Montant payé (€)") == "montant_paye" and tidy("LineTotal") == "line_total" and tidy("Disc %") == "disc_percent"
    assert table_name("Sales export 2025-12 (1)") == "sales" and table_name("2025") == "2025"


def test_the_same_header_twice_and_no_header():
    names, _, _ = read("a,a,\n1,2,3\n4,5,6\n")
    assert names == ["a", "a_2", "column_3"]
