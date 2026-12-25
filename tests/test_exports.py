"""Exports the way tills, web shops and accounting programs write them.

Most of these come from two reviews by another model, which found each one giving a wrong figure without a warning."""
from datetime import date, timedelta

import pytest

from tally.engine import Workspace
from tally.files import load
from tally.shop import Period, Report

TODAY = date(2026, 12, 24)
DEC = Period(start=date(2026, 12, 1), end=date(2027, 1, 1))


def open_(*files):
    con, done = load([(n, t.encode("utf8")) for n, t in files])
    w = Workspace(con, "x", "rules")
    w.notes = done.notes
    return w


def one(w, measure="sales", **more):
    a = w.report(Report(measure=measure, **more), today=TODAY)
    assert a["status"] == "answer", a["message"]
    return a["rows"][0][0]


def split(w, by, measure="sales"):
    return {r[0]: r[1] for r in w.report(Report(kind="split", by=by, measure=measure), today=TODAY)["rows"]}


def kinds(w):
    return {n["kind"] for n in w.notes}


HEAD = "Date,Item,Total\n"
NOV = HEAD + "13/11/2026,Tea,5\n14/11/2026,Mug,10\n15/11/2026,Tea,5\n"


def test_the_same_export_twice_counts_once():
    w = open_(("sales.csv", NOV), ("sales (1).csv", NOV))
    assert one(w) == 20 and "overlap" in kinds(w)


def test_a_longer_export_of_the_same_period_adds_only_what_is_new():
    w = open_(("sales.csv", NOV), ("sales december.csv", NOV + "16/12/2026,Mug,10\n"))
    assert one(w) == 30 and "overlap" in kinds(w)


def test_two_shops_with_one_equal_sale_keep_both():
    south = HEAD + "13/11/2026,Tea,5\n14/11/2026,Pen,1\n15/11/2026,Pen,2\n16/11/2026,Pen,3\n17/11/2026,Pen,4\n"
    w = open_(("sales north.csv", NOV + "17/11/2026,Tea,9\n"), ("sales south.csv", south))
    assert one(w) == 44 and "alike" in kinds(w)


def test_a_newer_version_of_an_invoice_replaces_the_old_one():
    head = "Invoice No,Customer,Date,Total,Status\n"
    w = open_(("invoices nov.csv", head + "I1,Ann,01/11/2026,10,Unpaid\nI2,Bob,13/11/2026,20,Unpaid\n"),
              ("invoices dec.csv", head + "I2,Bob,13/11/2026,20,Paid\nI3,Cy,13/12/2026,40,Unpaid\n"))
    assert one(w) == 70
    assert [r[0] for r in w.report(Report(kind="unpaid"), today=TODAY)["rows"]] == ["I3", "I1"]


def test_an_extra_column_does_not_split_the_list():
    w = open_(("sales_nov.csv", "Date,Item,Total,Note\n13/11/2026,Tea,5,gift\n14/11/2026,Mug,10,\n"),
              ("sales_dec.csv", "Date,Item,Total,Note\n13/12/2026,Tea,7,\n14/12/2026,Mug,8,\n"), )
    assert one(w) == 30


def test_returns_and_other_columns_are_never_mixed_in_silently():
    w = open_(("sales.csv", NOV), ("sales_returns.csv", NOV))
    assert one(w) == 20 and "apart" in kinds(w)
    w = open_(("sales.csv", NOV), ("sales2.csv", "Date,Total,Till,Shift\n16/12/2026,5,1,a\n17/12/2026,6,2,b\n"))
    assert "apart" in kinds(w)


@pytest.mark.parametrize("last", ["Total,1200", "TOTAL (GBP),1200", "Total Sales,1200", "Grand Total:,1200", ",1200"])
def test_a_total_under_two_columns(last):
    w = open_(("sales.csv", "Date,Item,Total\n" + "".join(f"{d}/12/2026,Tea,100\n" for d in range(1, 13)) + last.replace(",", ",,") + "\n"))
    assert one(w) == 1200
    if not last.startswith(","):
        con, done = load([("sales.csv", ("Date,Total\n" + "".join(f"{d}/12/2026,100\n" for d in range(1, 13)) + last + "\n").encode())])
        assert con.execute("SELECT sum(total) FROM sales").fetchone()[0] == 1200


@pytest.mark.parametrize("head,row,want,column", [
    ("Gross Sales,Total Tax", "100,20", 100, "gross_sales"), ("Price,Qty,Discount Total", "50,2,5", 100, None),
    ("Subtotal,Tax,Tip,Total", "90,10,5,105", 105, "total"), ("Net,VAT,Total inc VAT", "100,20,120", 120, "total_inc_vat"),
    ("Gross Sales,Discounts,Net Sales,Tax,Fees", "100,10,90,18,3", 90, "net_sales"),
    ("Netto,MwSt,Brutto", "100,19,119", 119, "brutto"), ("Montant HT,TVA,Montant TTC", "100,20,120", 120, "montant_ttc")])
def test_tax_discounts_and_tips_are_not_the_sales_figure(head, row, want, column):
    w = open_(("sales.csv", f"Date,Item,{head}\n13/12/2026,Tea,{row}\n14/12/2026,Mug,{row}\n"))
    assert one(w) == 2 * want and (column is None or w.shop.parts["money"].column == column)


def test_every_sales_figure_says_what_it_is_made_of():
    w = open_(("sales.csv", "Date,Item,Net,VAT,Total\n13/12/2026,Tea,100,20,120\n14/12/2026,Mug,50,10,60\n"))
    assert any("'total', which includes tax" in n for n in w.report(Report(), today=TODAY)["assumptions"])


def test_an_order_total_on_every_line_counts_once():
    text = ("Order No,Date,Item,Qty,Price,Order Total\n1,13/12/2026,Tea,1,10,30\n1,13/12/2026,Mug,1,20,30\n"
            "2,14/12/2026,Tea,1,10,10\n3,15/12/2026,Tea,2,10,40\n3,15/12/2026,Mug,1,20,40\n")
    w = open_(("sales.csv", text))
    assert one(w) == 80 and one(w, "orders") == 3 and split(w, "item") == {"Tea": 40, "Mug": 40}
    w = open_(("sales.csv", "\n".join(",".join(x for i, x in enumerate(line.split(",")) if i != 4) for line in text.splitlines())))
    assert one(w) == 80
    a = w.report(Report(kind="split", by="item"), today=TODAY)  # money can't be shared out over products, units can
    assert {x: y for x, y, *_ in a["rows"]} == {"Tea": 4, "Mug": 2} and any("Counted in units" in n for n in a["assumptions"])
    w = open_(("sales.csv", text.replace("Price", "Unit Price").replace("Order Total", "Order Total,Line Total")
               .replace(",30\n", ",30,15\n").replace(",10\n", ",10,10\n").replace(",40\n", ",40,20\n")))
    assert w.shop.parts["money"].column == "line_total"


SHOPIFY = ("Name,Financial Status,Paid at,Total,Taxes,Created at,Lineitem quantity,Lineitem name,Lineitem price,Billing Name,Refunded Amount\n"
           "#3,paid,2026-12-20 10:00:00 +0000,45.95,7,2026-12-20 10:00:00 +0000,1,Wax,6.00,Kira,0\n"
           "#3,,,,,2026-12-20 10:00:00 +0000,2,Mug,18.00,,\n"
           "#2,pending,,35.00,5,2026-12-19 10:00:00 +0000,1,Box,35.00,Grace,0\n"
           "#1,partially_refunded,2026-11-18 10:00:00 +0000,50.00,6,2026-11-18 09:00:00 +0000,2,Wax,6.00,Hugo,10\n"
           "#1,,,,,2026-11-18 09:00:00 +0000,2,Mug,18.00,,\n#1,,,,,2026-11-18 09:00:00 +0000,1,Pin,2.00,,\n"
           "#0,voided,,99.00,6,2026-11-18 09:00:00 +0000,2,Wax,6.00,Hugo,0\n")


def test_a_shopify_export():
    w = open_(("orders_export.csv", SHOPIFY))
    assert w.shop.date == "created_at" and "carried" in kinds(w)
    assert one(w) == pytest.approx(45.95 + 35 + 50 - 10) and one(w, "refunds") == 10
    assert one(w, "quantity", period=DEC) == 4 and one(w, "orders", period=DEC) == 2
    assert split(w, "item") == {"Wax": 18, "Mug": 72, "Box": 35, "Pin": 2}
    assert split(w, "customer") == {"Kira": pytest.approx(45.95), "Grace": 35, "Hugo": 40}


def test_quickbooks_headings_become_a_column():
    w = open_(("Sales by Customer Detail.csv", """My Co\n\n,Date,Num,Product/Service,Qty,Sales Price,Amount,Balance
Acme,,,,,,,\n,01/13/2026,205,Clean,2,18.50,37.00,37.00\n,01/14/2026,207,Deep,1,260.00,260.00,297.00\nTotal for Acme,,,,,,$297.00,
Bob,,,,,,,\n,01/15/2026,206,Clean,2,18.50,37.00,37.00\n,01/16/2026,208,Deep,1,260.00,260.00,297.00\n,01/16/2026,209,Deep,1,3.00,3.00,300.00
Total for Bob,,,,,,$300.00,\nTOTAL,,,,,,$597.00,\n"""))
    assert split(w, "customer") == {"Bob": 300, "Acme": 297} and one(w) == 597


def test_receipt_numbers_that_start_again_each_day():
    w = open_(("sales.csv", "Receipt No,Date,Item,Total\n" + "".join(f"{r},{d}/12/2026,Tea,10\n{r},{d}/12/2026,Mug,{d + r}\n" for d in (13, 14, 15) for r in (1, 2))))
    assert one(w, "orders") == 6 and one(w, "basket") == pytest.approx(one(w) / 6)


@pytest.mark.parametrize("rows,want", [("100,Done|-100,Refunded|40,Done", 40), ("100,Refunded|40,Done", 40), ("100,Cancelled|40,Done", 40)])
def test_refunds_come_off_once(rows, want):
    w = open_(("sales.csv", "Date,Item,Total,Status\n" + "".join(f"13/12/2026,Tea,{r}\n" for r in rows.split("|"))))
    assert one(w) == want


def test_margin_with_the_cost_of_the_line_and_with_costs_missing():
    w = open_(("sales.csv", "Date,Item,Qty,Total,COGS\n13/12/2026,Tea,10,100,60\n14/12/2026,Mug,1,10,5\n"))
    assert one(w, "margin") == 45
    w = open_(("sales.csv", "Date,Item,Qty,Total,Unit Cost\n13/12/2026,Tea,10,100,6\n14/12/2026,Mug,1,1000,\n"))
    a = w.report(Report(measure="margin"), today=TODAY)
    assert a["rows"][0][0] == 40 and any("1,000.00" in n for n in a["assumptions"])


def owed(text, name="invoices.csv"):
    a = open_((name, text)).report(Report(kind="unpaid"), today=TODAY)
    return len(a["rows"]), sum(r[-1] for r in a["rows"])


def test_what_is_owed():
    head = "Invoice No,Customer,Date,Due Date,Total,"
    row = "I{},Ann,13/11/2026,13/12/2026,{},{}\n"
    assert owed(head + "Amount Due,Status\n" + row.format(1, 1000, "300,Part paid") + row.format(2, 500, "500,Unpaid") + row.format(3, 200, "0,Paid")) == (2, 800)
    assert owed(head + "Status\n" + row.format(1, 400, "Unpaid") + row.format(2, 300, "Not paid") + row.format(3, 250, "Sent - overdue")
                + row.format(4, 10, "Paid") + row.format(5, 99, "Cancelled")) == (3, 950)
    assert owed(head + "Amount Paid,Status\n" + row.format(1, 1000, "700,Partial") + row.format(2, 500, "0,Unpaid") + row.format(3, 200, "200,Paid")) == (2, 800)
    assert owed(head + "Paid?,Date Paid\n" + row.format(1, 40, ",") + row.format(2, 30, "Yes,14/12/2026") + row.format(3, 20, "no,")) == (2, 60)


def test_an_invoice_with_several_lines_is_one_invoice():
    head = "Invoice No,Customer,Date,Due Date,Item,{},Status\n"
    a, b = "I1,Ann,13/11/2026,13/12/2026,Tea,{},Unpaid\n", "I1,Ann,13/11/2026,13/12/2026,Mug,{},Unpaid\n"
    assert owed(head.format("Invoice Total") + a.format(100) + b.format(100)) == (1, 100)
    assert owed(head.format("Line Total") + a.format(60) + b.format(40)) == (1, 100)


@pytest.mark.parametrize("extra", ["", ",Due Date"])
def test_a_list_of_invoices_is_also_the_sales(extra):
    w = open_(("invoices.csv", f"Invoice No,Customer,Date,Description,Net,VAT,Total,Paid{extra}\n" + "".join(
        f"I{i},C{i % 3},{i}/11/2026,Job,100,20,120,{'Y' if i % 2 else ''}{',13/12/2026' if extra else ''}\n" for i in range(1, 15))))
    a = w.ask("how much have I invoiced this year", TODAY)
    assert a["rows"] == [[1680]] and any("paid or not" in n for n in a["assumptions"])
    assert w.ask("how much has C1 paid me", TODAY)["rows"] == [[360, 3]]  # I1, I7 and I13


def test_german_headers():
    w = open_(("rechnungen_2026.csv", "Rechnungsnummer;Rechnungsdatum;Kunde;Leistung;Menge;Nettobetrag;MwSt;Bruttobetrag;Status\n"
               "RE-1;13.01.2026;Hotel;Reinigung;1;100,00;19,00;119,00;bezahlt\nRE-2;14.01.2026;Praxis;Reinigung;2;200,00;38,00;238,00;offen\n"))
    assert one(w) == 357 and one(w, "tax") == 57
    assert w.report(Report(kind="unpaid"), today=TODAY)["rows"][0][-1] == 238


def test_no_percentage_against_a_period_the_data_does_not_cover():
    w = open_(("sales.csv", "Date,Item,Total\n13/11/2025,Tea,5\n14/06/2026,Mug,100\n15/12/2026,Tea,50\n"))
    a = w.ask("sales this year vs last year", TODAY)
    assert not any("up" in n.split() for n in a["assumptions"]) and any("isn't complete" in n for n in a["assumptions"])


def test_an_export_that_stops_early_is_compared_day_for_day():
    text = "Date,Item,Total\n" + "".join(f"{d}/{m}/2026,Tea,10\n" for m in (11, 12) for d in range(1, 31 if m == 11 else 19))
    card = open_(("sales.csv", text)).home(TODAY)[0]
    assert card["title"] == "Sales this month, to 18 Dec" and [r[1] for r in card["answer"]["rows"]] == [180, 180]


def test_category_is_not_the_type_of_transaction():
    w = open_(("till.csv", "Date,Type,Item,Category,Total\n13/12/2026,Sale,Latte,Coffee,3\n14/12/2026,Refund,Toast,Food,-2\n"))
    assert split(w, "category") == {"Coffee": 3, "Food": -2} and one(w, "refunds") == 2


def test_a_stray_cell_far_away_does_not_stall_excel():
    import io
    import time

    import openpyxl
    book = openpyxl.Workbook()
    ws = book.active
    for r in (["Date", "Item", "Total"], [date(2026, 12, 13), "Tea", 5], [date(2026, 12, 14), "Mug", 6]):
        ws.append(r)
    ws.cell(20000, 200).value = " "
    out = io.BytesIO()
    book.save(out)
    began = time.monotonic()
    con, _ = load([("sales.xlsx", out.getvalue())])
    assert con.execute("SELECT sum(total) FROM sales").fetchone()[0] == 11 and time.monotonic() - began < 15


# -- bookings, invoices and wording -------------------------------------------------------------------
PAYPAL = ("Date,Name,Type,Status,Currency,Gross,Fee,Item Title,Transaction ID\n11/13/2026,Ann,Express Checkout Payment,Completed,USD,100.00,-3.00,Mug,T1\n"
          "11/14/2026,Bo,Express Checkout Payment,Pending,USD,40.00,0,Mug,T2\n11/15/2026,,General Withdrawal,Completed,USD,-60.00,0,,T3\n"
          "11/16/2026,Clay Co,PreApproved Payment Bill User Payment,Completed,USD,-25.00,0,,T4\n11/17/2026,Ann,Payment Refund,Completed,USD,-10.00,0,Mug,T5\n")


def test_a_payment_account_holds_more_than_sales():
    w = open_(("Download.CSV", PAYPAL))
    assert one(w) == 90 and one(w, "refunds") == 10 and one(w, "orders") == 1
    notes = w.report(Report(), today=TODAY)["assumptions"]
    assert any("general withdrawal" in n and "pending" in n for n in notes)


def test_checkouts_nobody_paid_are_not_sales():
    head = "Order Number,Order Status,Order Date,Item Name,Quantity,Order Total\n"
    assert one(open_(("orders.csv", head + "1,completed,2026-11-02,Candle,1,10\n2,pending,2026-11-03,Candle,1,90\n3,completed,2026-11-13,Box,1,5\n"))) == 15


def test_voided_lines_and_net_prices_of_a_restaurant_till():
    w = open_(("ItemSelectionDetails.csv", "Order Id,Sent Date,Server,Menu Item,Gross Price,Discount,Net Price,Qty,Tax,Tip,Void?\n"
               "1,11/13/26 7:12 PM,Gia,Pizza,26,0,26,2,2.6,3,false\n1,11/13/26 7:12 PM,Gia,Water,3,0,3,1,.3,0,false\n"
               "2,11/14/26 12:05 AM,Gia,Pizza,13,0,13,1,1.3,0,false\n3,11/14/26 12:30 PM,Hugo,Pizza,13,0,13,1,1.3,0,true\n"))
    assert one(w) == 42 and one(w, "quantity") == 4
    assert split(w, "hour") == {"00:00": 13, "19:00": 29}


def test_a_price_can_be_for_one_piece_or_for_the_line():
    rows = "13/11/2026,Tea,1,{}\n14/11/2026,Tea,3,{}\n15/11/2026,Tea,2,{}\n"
    assert one(open_(("sales.csv", "Date,Item,Qty,Price\n" + rows.format(5, 5, 5)))) == 30
    assert one(open_(("sales.csv", "Date,Item,Qty,Price\n" + rows.format(5, 15, 10)))) == 30


def test_a_booking_list_counts_what_was_done():
    w = open_(("bookings.csv", "Appointment Date,Client Name,Service,Staff Member,Price,Status\n13/11/2026,Dana,Cut,Amy,£22.00,Completed\n"
               "14/11/2026,Gus,Cut,Amy,£22.00,No show\n15/11/2026,Dana,Colour,Bea,£60.00,Completed\n28/12/2026,Gus,Cut,Amy,£22.00,Booked\n"))
    assert one(w) == 82 and split(w, "customer") == {"Dana": 82}


MONEY = "Date,Customer,Qty,Total,Currency\n13/11/2026,A,1,100,GBP\n14/11/2026,A,1,50,GBP\n15/11/2026,Bob,1,100,USD\n16/11/2026,C,1,70,EUR\n"


def test_currencies_are_never_added_up():
    w = open_(("sales.csv", MONEY))
    a = w.report(Report(), today=TODAY)
    assert a["rows"] == [[150]] and "GBP" in a["reading"] and any("100.00 USD" in n and "70.00 EUR" in n for n in a["assumptions"])
    assert split(w, "currency") == {"GBP": 150, "USD": 100, "EUR": 70}
    assert w.ask("sales in euros", TODAY)["rows"] == [[70]] and w.ask("how much did Bob spend", TODAY)["rows"] == [[100]]
    assert w.home(TODAY)[0]["title"].endswith("(GBP)")


def test_what_is_owed_in_two_currencies():
    w = open_(("invoices.csv", "Invoice No,Customer,Date,Due Date,Total,Currency,Status\nI1,A,13/11/2026,13/12/2026,100,GBP,Unpaid\n"
               "I2,B,14/11/2026,14/12/2026,50,EUR,Unpaid\nI3,B,14/11/2026,14/12/2026,5,EUR,Paid\n"))
    assert "50.00 EUR and 100.00 GBP" in w.report(Report(kind="unpaid"), today=TODAY)["reading"]


def test_xero_headers():
    text = ("ContactName,InvoiceNumber,InvoiceDate,DueDate,Total,TaxTotal,InvoiceAmountPaid,InvoiceAmountDue,Status\n"
            "Kemp & Sons,I1,13/10/2026,13/11/2026,1000,160,900,100,Awaiting Payment\nBeta,I2,14/10/2026,14/11/2026,200,30,200,0,Paid\n"
            "Beta,I3,14/10/2026,14/11/2026,70,30,0,70,Draft\n")
    assert owed(text, "SalesInvoices.csv") == (1, 100)
    w = open_(("SalesInvoices.csv", text))
    assert split(w, "customer") == {"Kemp & Sons": 1000, "Beta": 200}
    assert w.ask("how much does Kemp & Sons owe", TODAY)["rows"][0][-1] == 100


def test_two_equal_unpaid_jobs_are_two_jobs():
    assert owed("Date,Customer,Job,Amount,Paid?\n13/11/2026,Ann,Mow,35,no\n20/11/2026,Ann,Mow,35,\n21/11/2026,Bo,Mow,35,yes\n", "jobs.csv") == (2, 70)


ORDERS = "Order Number,Order Status,Order Date,Item Name,Quantity,Item Cost,Order Total\n"


def order(n, status, day):
    return f"{n},{status},{day},Candle,1,10,30\n{n},{status},{day},Box,1,20,30\n"


def test_an_order_that_was_refunded_later_is_replaced_whole():
    old = ORDERS + order(1, "completed", "2026-11-02") + order(2, "completed", "2026-11-03") + "3,completed,2026-11-14,Candle,1,10,10\n"
    new = old.replace(order(1, "completed", "2026-11-02"), order(1, "refunded", "2026-11-02")) + "4,completed,2026-12-04,Candle,1,10,10\n"
    w = open_(("orders.csv", old), ("orders (1).csv", new))
    assert one(w) == 50 and one(w, "quantity") == 4 and one(w, "orders") == 3 and "overlap" in kinds(w)


def test_two_tills_with_the_same_receipt_numbers_stay_two():
    head, w = "Receipt No,Date,Item,Total\n", None
    north = head + "".join(f"{i},{13 + i % 5}/11/2026,Tea,{i}\n" for i in range(1, 12))
    south = head + "".join(f"{i},{14 + i % 7}/11/2026,{'Mug' if i % 2 else 'Pen'},{20 - i}\n" for i in range(1, 12))
    w = open_(("sales north.csv", north), ("sales south.csv", south))
    assert one(w) == 66 + 154


def test_a_sheet_with_a_column_per_month():
    first = "Bakery sales\n\nProduct,Jan-26,Feb-26,Mar-26,Total\nRoll,10,20,30,60\nBun,1,2,3,6\nTotal,11,22,33,66\n"
    w = open_(("bakery by month.csv", first))
    assert one(w) == 66 and split(w, "month") == {"2026-01-01": 11, "2026-02-01": 22, "2026-03-01": 33} and "pivot" in kinds(w)
    assert [c["title"] for c in w.home(TODAY)][:2] == ["Sales in March 2026", "Sales over the last 12 months"]
    later = first.replace("Mar-26,", "Mar-26,Apr-26,").replace("30,60", "35,40,105").replace("3,6\n", "3,4,10\n").replace("33,66", "38,44,115")
    assert one(open_(("bakery by month.csv", first), ("bakery by month (apr).csv", later))) == 115
    assert w.ask("busiest day", TODAY)["status"] == "refuse"


def test_american_dates_are_recognised_by_their_order():
    w = open_(("sales.csv", "Date,Item,Total\n" + "".join(f"11/{d:02d}/2026,Tea,1\n" for d in range(2, 13)) + "12/01/2026,Tea,1\n12/02/2026,Tea,1\n"))
    assert split(w, "month") == {"2026-11-01": 11, "2026-12-01": 2} and "dates" in kinds(w)


def test_first_and_last_name_are_one_customer():
    w = open_(("orders.csv", "Order Number,Order Date,Billing First Name,Billing Last Name,Item Name,Quantity,Order Total\n"
               "1,2026-11-13,Ann,Lee,Mug,1,5\n2,2026-11-14,Ann,Poe,Mug,1,7\n"))
    assert split(w, "customer") == {"Ann Lee": 5, "Ann Poe": 7}


def test_a_person_can_say_where_the_sales_are():
    w = open_(("thing.csv", "When,Zork,Blah\n13/11/2026,5,x\n14/11/2026,6,y\n"))
    assert not w.shop and [p["part"] for p in w.overview()["parts"]][:2] == ["date", "money"]
    assert "Your data" in w.ask("sales in november", TODAY)["message"]
    w.use("money", "thing.zork")
    assert w.ask("sales in november", TODAY)["rows"] == [[11]] and w.home(TODAY)


def shop_of_a_year():
    """A till export with everything in it, and the same sales as plain Python rows."""
    import random
    rnd, day, n, rows = random.Random(7), date(2026, 8, 3), 0, []
    menu = [("Flat White", "Coffee", 3.0, 1.0), ("Latte", "Coffee", 3.5, 1.25), ("Carrot Cake", "Bakery", 4.0, 1.5), ("Lemon Cake", "Bakery", 3.8, 1.4)]
    while day < date(2026, 12, 20):
        for _ in range(rnd.randint(0, 3)):
            n += 1
            who, hour = rnd.choice(["Ann Lee", "Bob Stone", "Cara Diaz"] if day.month > 8 else ["Ann Lee", "Finn Gray"]), rnd.randint(8, 18)
            status, pay = "Refunded" if rnd.random() < .1 else "Completed", rnd.choice(["Card", "Cash"])
            for item, kind, price, cost in rnd.sample(menu, rnd.randint(1, 3)):
                q = rnd.randint(1, 3)
                rows.append(dict(n=n, day=day, hour=hour, item=item, kind=kind, q=q, total=round(q * price, 2), cost=round(q * cost, 2), pay=pay, who=who, ok=status == "Completed"))
        day += timedelta(days=1)
    text = "Receipt No,Date,Time,Item,Category,Qty,Unit Price,Total,Cost,Payment Method,Staff,Customer,Status\n" + "".join(
        f"{r['n']},{r['day']:%d/%m/%Y},{r['hour']:02d}:15,{r['item']},{r['kind']},{r['q']},{r['total'] / r['q']:.2f},{r['total']},{r['cost']},{r['pay']},Mia,{r['who']},"
        f"{'Completed' if r['ok'] else 'Refunded'}\n" for r in rows)
    return open_(("sales.csv", text)), [r for r in rows if r["ok"]], rows


def test_everyday_questions_against_plain_python():
    w, good, every = shop_of_a_year()

    def total(test=lambda r: True, key="total"):
        return round(sum(r[key] for r in good if test(r)), 2)

    def ask(q):
        a = w.ask(q, TODAY)
        assert a["status"] == "answer", (q, a["message"])
        return a["rows"]
    days = {r["day"] for r in good}
    orders = {r["n"] for r in good}
    last = max(date(2026, 12, 24) - timedelta(days=i) for i in range(1, 8) if (date(2026, 12, 24) - timedelta(days=i)).weekday() == 5)
    single = {
        "what did we take on saturday": total(lambda r: r["day"] == last),
        "what did we take on saturdays": total(lambda r: r["day"].weekday() == 5),
        "average takings per day": round(total() / len(days), 2),
        "how much do we make on an average saturday": round(total(lambda r: r["day"].weekday() == 5) / len({d for d in days if d.weekday() == 5}), 2),
        "how many lattes a day do we sell": round(total(lambda r: r["item"] == "Latte", "q") / len(days), 2),
        "sales excluding latte": total(lambda r: r["item"] != "Latte"),
        "takings without coffee in october": total(lambda r: r["kind"] != "Coffee" and r["day"].month == 10),
        "how many cakes did we sell": total(lambda r: "Cake" in r["item"], "q"),
        "how much did we sell before noon": total(lambda r: r["hour"] < 12),
        "sales after 3pm": total(lambda r: r["hour"] >= 15),
        "sales between 9am and 11am": total(lambda r: 9 <= r["hour"] < 11),
        "sales in q3": total(lambda r: r["day"].month in (8, 9)),
        "sales from 15/11/2026 to 1/12/2026": total(lambda r: date(2026, 11, 15) <= r["day"] <= date(2026, 12, 1)),
        "what's my profit": round(total() - total(key="cost"), 2),
        "how much has cara spent": total(lambda r: r["who"] == "Cara Diaz"),
        "how many times did ann lee come in": len({r["n"] for r in good if r["who"] == "Ann Lee"}),
        "how many refunds": len({r["n"] for r in every} - orders),
        "what's the total since november": total(lambda r: r["day"].month >= 11),
    }
    for q, want in single.items():
        assert ask(q)[0][0] == pytest.approx(want, abs=0.006), q
    assert ask("how many items per order")[0][0] == pytest.approx(total(key="q") / len(orders))
    share, part, whole = ask("what percentage of sales are card")[0]
    assert (part, whole, share) == (pytest.approx(total(lambda r: r["pay"] == "Card")), pytest.approx(total()), pytest.approx(part / whole * 100, abs=.051))
    assert dict(map(tuple, ask("weekend vs weekday sales"))) == pytest.approx({"Weekend": total(lambda r: r["day"].weekday() > 4),
                                                                               "Monday to Friday": total(lambda r: r["day"].weekday() < 5)})
    assert {r[0]: r[1] for r in ask("latte or flat white, which sells more")} == pytest.approx({x: total(lambda r, x=x: r["item"] == x) for x in ("Latte", "Flat White")})
    assert {r[0]: r[1] for r in ask("which customers bought latte")} == {x: total(lambda r, x=x: (r["who"], r["item"]) == (x, "Latte"), "q") for x in {r["who"] for r in good if r["item"] == "Latte"}}
    first = {x: min(r["day"] for r in good if r["who"] == x) for x in {r["who"] for r in good}}
    assert {r[0] for r in ask("how many new customers in september")} == {x for x, d in first.items() if d.month == 9}
    assert ask("when did finn gray last visit")[0][0] == str(max(r["day"] for r in good if r["who"] == "Finn Gray"))
    assert [r[0] for r in ask("who hasn't been in for a while")] == ["Finn Gray"] == [r[0] for r in ask("which customers have stopped coming")]
    with_latte = {r["n"] for r in good if r["item"] == "Latte"}
    assert {r[0]: r[1] for r in ask("what do people buy with latte")} == {
        x: len({r["n"] for r in good if r["item"] == x} & with_latte) for x in ("Flat White", "Carrot Cake", "Lemon Cake")}
    both = {(r[0], r[1]): r[2] for r in ask("monthly sales by category")}
    assert sum(both.values()) == pytest.approx(total())
    assert both["2026-10-01", "Coffee"] == pytest.approx(total(lambda r: r["kind"] == "Coffee" and r["day"].month == 10))


def test_plain_words_mean_a_comparison():
    w, good, _ = shop_of_a_year()
    for q in ("how's business", "did we do better than last month", "am i on track to beat last month", "percentage growth since last month"):
        r = w.ask(q, TODAY)["report"]
        assert (r["period"]["start"], r["against"]["start"]) == ("2026-12-01", "2026-11-01"), q
    for q in ("how much more did we make in november than october", "was november better than october", "compare october to november"):
        r = w.ask(q, TODAY)["report"]
        assert (r["period"]["start"], r["against"]["start"]) == ("2026-11-01", "2026-10-01"), q
    assert w.ask("sales on 3/4/2026", TODAY)["status"] == "clarify"
    for q in ("how much stock do i have left", "how much did we spend on rent", "how much is a latte", "what is the weather", "what will we sell next month"):
        assert w.ask(q, TODAY)["status"] == "refuse", q


def test_a_cost_can_be_for_one_piece_or_for_the_line():
    rows = "13/11/2026,Tea,1,5,{}\n14/11/2026,Tea,3,15,{}\n15/11/2026,Mug,2,20,{}\n16/11/2026,Mug,1,10,{}\n"
    for costs in ((2, 2, 4, 4), (2, 6, 8, 4)):
        assert one(open_(("sales.csv", "Date,Item,Qty,Total,Cost\n" + rows.format(*costs))), "margin") == 30


def test_questions_that_used_to_be_refused():
    w = open_(("orders.csv", "Order Number,Created Date,Description,Customer Email,Amount,Fee\n1,2026-11-13,Lavender Soy Candle,a@b.co,10,1\n"
               "2,2026-11-20,Cedar Soy Candle,a@b.co,20,2\n"))
    for q, want in (("how much money came in last month", 30), ("how much did stripe take in fees", 3), ("sales since november", 30),
                    ("how many lavender candles did we sell in november", 1), ("average payment", 15)):
        assert w.ask(q, TODAY)["rows"] == [[want]], q
    assert "'purple'" in w.ask("purple sales", TODAY)["message"]


# -- more export layouts ------------------------------------------------------------------------------



def test_bookings_still_to_come_are_not_sales():
    rows = [("2026-12-01", "Ann", "Cut", 30, "Completed"), ("2026-12-10", "Bo", "Cut", 30, "Completed"), ("2026-12-11", "Bo", "Colour", 90, "No Show"),
            ("2026-12-12", "Ann", "Cut", 30, "Cancelled"), ("2027-01-05", "Ann", "Colour", 90, "Confirmed"), ("2027-01-06", "Bo", "Cut", 30, "Confirmed")]
    w = open_(("salon.csv", "Date,Client,Service,Total,Status,Team member\n" + "".join(f"{a},{b},{c},{d},{e},Sam\n" for a, b, c, d, e in rows)))
    today = TODAY.replace(year=2026, month=12, day=20)
    assert one(w) == 60 and w.ask("total sales", today)["rows"] == [[60]]
    assert w.ask("how many no shows have we had", today)["rows"] == [["no show", 1, 90]]
    assert sum(r[1] for r in w.ask("upcoming bookings", today)["rows"]) == 2
    assert w.ask("who is my best team member", today)["rows"][0][:2] == ["Sam", 60]
    assert w.ask("how many bookings will we get next year", today)["status"] != "answer"


def test_an_order_number_beats_a_transaction_number():
    w = open_(("etsy.csv", "Sale Date,Item Name,Buyer,Quantity,Price,Coupon Code,Discount Amount,Order Shipping,Item Total,Transaction ID,Order ID,Ship Country\n"
                           "12/13/2026,Mug,Ann,1,20,SAVE5,5,4,20,901,77,France\n12/13/2026,Tag,Ann,1,10,SAVE5,2,4,10,902,77,France\n12/14/2026,Mug,Bo,1,20,,0,6,20,903,78,Spain\n"))
    assert one(w, "orders") == 2
    assert w.ask("how much shipping did customers pay", TODAY)["rows"] == [[10]]
    assert w.ask("how much did the SAVE5 code cost me", TODAY)["rows"] == [[7]]
    assert {x: y for x, y, *_ in w.ask("which countries do I sell to", TODAY)["rows"]} == {"France": 30, "Spain": 20}


def test_what_was_spent_never_comes_from_the_sales():
    sales = ("sales.csv", "Date,Customer,Service,Amount\n01/12/2026,Ann,Pipes,500\n13/12/2026,Bo,Boiler,900\n")
    w = open_(sales)
    for q in ("how much did I spend on materials", "what did we spend this year", "how much did I pay my staff"):
        assert w.ask(q, TODAY)["status"] == "refuse", q
    w = open_(sales, ("expenses.csv", "Date,Category,Vendor,Amount\n02/12/2026,Materials,Plumb Co,120\n14/12/2026,Fuel,Shell,60\n15/12/2026,Materials,Plumb Co,30\n"))
    assert w.ask("total sales", TODAY)["rows"] == [[1400]]
    assert w.ask("how much did I spend on materials", TODAY)["rows"] == [[150]]
    assert w.ask("what did I make after expenses", TODAY)["rows"][0] == ["Left after expenses", 1190]
    assert {x: y for x, y, *_ in w.ask("expenses by category", TODAY)["rows"]} == {"Materials": 150, "Fuel": 60}


def test_products_in_a_list_of_their_own():
    w = open_(("invoices.csv", "Invoice No,Invoice Date,Customer,Net,VAT,Total\n1,01/12/2026,Ann,50,10,60\n2,13/12/2026,Bo,30,6,36\n3,14/12/2026,Ann,20,4,24\n"),
              ("invoice_lines.csv", "Line ID,Invoice No,Product,Qty,Unit Price,Line Total\n1,1,Oil,2,10,20\n2,1,Salt,3,10,30\n3,2,Oil,3,10,30\n4,3,Salt,2,10,20\n"))
    assert w.ask("total sales", TODAY)["rows"] == [[120]]
    assert {x: y for x, y, *_ in w.ask("sales by product", TODAY)["rows"]} == {"Oil": 50, "Salt": 50}
    assert w.ask("how many oil did we sell", TODAY)["rows"] == [[5]]
    assert w.ask("how much oil did Ann buy", TODAY)["rows"][0][0] in (20, 2)


def test_a_whole_sale_in_one_cell_is_split_into_products():
    w = open_(("sumup.csv", 'Date,Transaction ID,Transaction type,Description,Total,Tip amount\n01/12/2026,T1,Sale,"1 x Brownie, 2 x Wrap",20,1\n'
                            '02/12/2026,T2,Sale,"3 x Brownie",12,0\n03/12/2026,T3,Refund,"1 x Brownie",-4,0\n'))
    assert one(w) == 28 and w.ask("total tips", TODAY)["rows"] == [[1]]
    assert w.ask("how many brownies have I sold", TODAY)["rows"] == [[3]]
    assert w.ask("average sale", TODAY)["rows"] == [[14]]


def test_french_invoices_with_accents():
    w = open_(("factures.csv", "Numéro;Type;Date d'émission;Date d'échéance;Client;Total HT;TVA;Total TTC;Statut\n"
                               "F1;Facture;01/10/2026;31/10/2026;Zoé;100,00;10,00;110,00;Payée\nF2;Facture;02/10/2026;01/11/2026;Zoé;200,00;20,00;220,00;En retard\n"
                               "F3;Facture;10/12/2026;09/01/2027;Léo;300,00;30,00;330,00;Envoyée\nF4;Avoir;11/12/2026;11/12/2026;Zoé;-50,00;-5,00;-55,00;Payée\n"))
    assert sum(r[-1] for r in w.ask("how much is still unpaid", TODAY)["rows"]) == 550
    assert [r[0] for r in w.ask("which invoices are late", TODAY)["rows"]] == ["F2"]
    assert w.ask("how many credit notes did I issue", TODAY)["rows"] == [[1, 55]]


def test_month_headings_between_the_rows_are_not_rows():
    w = open_(("sales.csv", "Inv,Date,Client,Amount,Method\nJANUARY,,,,\n1,05/01/2026,Ann,10,Card\n2,16/01/2026,Bo,20,Cash\nFEBRUARY,,,,\n3,17/02/2026,Ann,30,Card\n4,18/02/2026,Bo,40,Card\n5,19/02/2026,Bo,50,Card\n"))
    assert one(w) == 150 and w.model.tables[0].rows == 5


def test_a_question_with_an_unknown_word_offers_the_rest_of_it():
    w = open_(("sales.csv", "Date,Item,Total\n13/12/2026,Tea,100\n14/12/2026,Mug,50\n"))
    a = w.ask("sales by month for wagons", TODAY)
    assert a["status"] == "refuse" and "wagons" in a["message"] and w.ask(a["options"][0], TODAY)["status"] == "answer"


def test_sales_before_tax():
    w = open_(("sales.csv", "Date,Order,Item,Net,VAT,Total\n13/12/2026,1,Tea,100,20,120\n14/12/2026,2,Mug,50,10,60\n14/12/2026,3,Mug,-50,-10,-60\n"))
    assert w.ask("total sales", TODAY)["rows"] == [[120]]
    for q in ("sales before tax", "net sales", "sales excluding vat"):
        assert w.ask(q, TODAY)["rows"] == [[100]], q
    assert {r[0]: r[1] for r in w.ask("net sales by product", TODAY)["rows"]} == {"Tea": 100, "Mug": 0}
    assert w.ask("sales including vat", TODAY)["rows"] == [[120]]
    w = open_(("sales.csv", "Date,Order,Item,Net,VAT,Total\n13/12/2026,1,Tea,100,20,120\n14/12/2026,2,Mug,50,10,60\n"),
              ("expenses.csv", "Date,Category,Amount\n13/12/2026,Rent,40\n"))
    assert w.ask("profit", TODAY)["rows"][0] == ["Left after expenses", 110]  # not 140: the VAT isn't theirs


BOOKS = [("customers.csv", "Customer Code,Customer Name,Town,Account Manager\nC1,Ann Foods,Leeds,Sam\nC2,Bo & Sons,York,Lou\n"),
         ("invoices.csv", "Invoice No,Invoice Date,Due Date,Customer Code,Net,VAT,Gross,Status\n1,01/10/2026,31/10/2026,C1,50,10,60,Paid\n2,13/11/2026,13/12/2026,C2,40,8,48,Overdue\n"
                          "3,14/12/2026,17/12/2026,C1,20,4,24,Unpaid\n4,15/12/2026,30/12/2026,C2,30,6,36,Unpaid\n"),
         ("lines.csv", "Invoice No,Product,Product Group,Qty,Unit Price,Line Total\n1,Olive Oil 5L,Oils,2,10,20\n1,Salt 1kg,Dry,3,10,30\n2,Olive Oil 5L,Oils,4,10,40\n3,Salt 1kg,Dry,2,10,20\n4,Salt 1kg,Dry,3,10,30\n")]


def test_a_product_named_in_the_question_is_never_dropped():
    w = open_(*BOOKS)
    today = TODAY.replace(year=2026, month=12, day=20)
    assert [r[:2] for r in w.ask("who buys the most olive oil", today)["rows"]] == [["Bo & Sons", 40], ["Ann Foods", 20]]
    assert {r[0]: r[1] for r in w.ask("what does ann foods usually buy", today)["rows"]} == {"Olive Oil 5L": 20, "Salt 1kg": 50}
    assert {r[0]: r[1] for r in w.ask("sales by account manager", today)["rows"]} == {"Sam": 84, "Lou": 84}


def test_who_owes_and_when_it_is_due():
    w = open_(*BOOKS)
    today = TODAY.replace(year=2026, month=12, day=20)
    assert w.ask("which customers owe the most", today)["rows"] == [["Bo & Sons", 84, 2], ["Ann Foods", 24, 1]]
    assert w.ask("oldest unpaid invoice", today)["rows"][0][0] in (2, "2")
    assert [str(r[0]) for r in w.ask("biggest unpaid invoice", today)["rows"]][0] == "2"
    assert [str(r[0]) for r in w.ask("what's due in the next 14 days", today)["rows"]] == ["4"]
    assert w.ask("how much has ann foods paid", today)["rows"][0][0] == 60


def test_part_of_a_customers_name_is_enough():
    w = open_(("sales.csv", "Date,Customer,Total\n13/12/2026,Harbor View Apartments,100\n14/12/2026,Bright Dental Group,50\n14/12/2026,Bright Smiles,7\n"))
    assert w.ask("total for harbor view", TODAY)["rows"] == [[100]]
    assert w.ask("how much did bright dental spend", TODAY)["rows"] == [[50]]
    assert w.ask("how much did bright spend", TODAY)["status"] == "clarify"


def test_figures_set_against_the_sales():
    w = open_(("pay.csv", "id,Created date (UTC),Amount,Amount Refunded,Fee,Description,Status,Customer Email\nch_1,2026-11-13 10:00,100,0,3,Drop-in Class,Paid,ann1@example.com\n"
                          "ch_2,2026-11-27 11:00,60,20,2,10 Class Pack,Paid,bo@example.com\nch_3,2026-12-14 12:00,40,0,1,Drop-in Class,Paid,ann1@example.com\n"))
    assert w.ask("refund rate", TODAY)["rows"] == [[10, 20, 200]]
    assert w.ask("income after fees", TODAY)["rows"] == [["Left after fee", 174], ["Sales", 180], ["Fee", -6]]
    assert w.ask("fees as a percentage of sales in november", TODAY)["rows"] == [[3.6, 5, 140]]
    assert w.ask("average fee", TODAY)["rows"] == [[2, 3]]
    assert w.ask("how many drop in classes", TODAY)["rows"] == [[2]]
    assert w.ask("how much did ann1 spend", TODAY)["rows"] == [[140]]
    assert w.ask("black friday sales", TODAY)["rows"] == [[40]]
    assert len(w.ask("orders over 50", TODAY)["rows"]) == 1


def test_places_and_accents_as_people_type_them():
    w = open_(("orders.csv", "Order,Date,Customer,Shipping Province,Shipping Country,Total\n1,13/12/2026,Zoé Léger,TX,US,100\n2,14/12/2026,Bo,NY,US,50\n"))
    assert w.ask("sales in texas", TODAY)["rows"] == [[100]] and w.ask("sales in new york", TODAY)["rows"] == [[50]]
    assert w.ask("how much did zoe leger spend", TODAY)["rows"] == [[100]]
    a = w.ask("sales in ohio", TODAY)
    assert a["status"] == "refuse" and "no sales for Ohio" in a["message"]
    assert w.ask("drop table orders", TODAY)["status"] == "refuse"


XERO = ("SalesInvoices.csv", "ContactName,InvoiceNumber,InvoiceDate,DueDate,Total,TaxTotal,InvoiceAmountPaid,InvoiceAmountDue,Description,Quantity,UnitAmount,LineAmount,TaxAmount,Currency,Type,Status\n"
        "Ann,1,01/10/2026,31/10/2026,60,10,60,0,Boiler service,1,30,30,6,GBP,Sales invoice,Paid\nAnn,1,01/10/2026,31/10/2026,60,10,60,0,Parts,1,20,20,4,GBP,Sales invoice,Paid\n"
        "Bo,2,02/11/2026,17/11/2026,120,20,0,120,Boiler service,1,40,40,8,GBP,Sales invoice,Awaiting Payment\nBo,2,02/11/2026,17/11/2026,120,20,0,120,Labour,1,60,60,12,GBP,Sales invoice,Awaiting Payment\n"
        "Cy,3,20/10/2026,10/12/2026,24,4,0,24,Parts,1,5,5,1,GBP,Sales invoice,Awaiting Payment\nCy,3,20/10/2026,10/12/2026,24,4,0,24,Labour,1,15,15,3,GBP,Sales invoice,Awaiting Payment\n")


def test_tax_of_a_whole_invoice_counts_once():
    w = open_(XERO)
    today = TODAY.replace(year=2026, month=12, day=20)
    a = w.ask("how much vat have i charged", today)
    assert a["rows"] == [[34]] and "Tax here is the column 'tax amount'." in a["assumptions"]
    a = w.ask("total sales", today)
    assert a["rows"] == [[170]] and "With the tax that is 204.00." in a["assumptions"]
    assert w.ask("which invoices are more than 30 days late?", today)["rows"][0][0] in (2, "2")
    assert len(w.ask("which invoices are more than 30 days late?", today)["rows"]) == 1
    # Without a tax figure per line, the invoice's own is still counted once.
    whole = open_((XERO[0], "\n".join(",".join(x for i, x in enumerate(line.split(",")) if i != 12) for line in XERO[1].splitlines())))
    assert whole.ask("total vat", today)["rows"] == [[34]]


def test_a_coupon_does_not_tell_two_orders_apart():
    head = "Name,Created at,Financial Status,Total,Discount Code,Lineitem quantity,Lineitem name,Lineitem price,Billing Name\n"
    row = "#{n},2026-12-{d:02d} 10:00,paid,20,{c},2,{i},10,Buyer{n}\n"
    first = head + "".join(row.format(n=n, d=n, c="WELCOME" if n % 3 == 0 else "", i="Mug" if n % 2 else "Cup") for n in range(1, 11))
    second = head + "".join(row.format(n=n, d=n, c="WELCOME" if n % 3 == 0 else "", i="Mug" if n % 2 else "Cup") for n in range(6, 14))
    w = open_(("orders_1.csv", first), ("orders_2.csv", second))
    assert {x[0]: x[1] for x in w.ask("units sold by product", TODAY.replace(year=2026, month=12, day=20))["rows"]} == {"Mug": 14, "Cup": 12}


def test_a_diary_kept_by_hand():
    w = open_(("diary.csv", "Date,Dog,Owner,Service,Price,Tip,Paid,Notes\n01/12/2026,Rex,Ann,Full groom,40,2,cash,\n02/12/2026,Rex,Ann,Nail trim,10,,card,\n"
                            "08/12/2026,Fido,Bo,Full groom,45,3,Cash,\n09/12/2026,Fido,Bo,Full groom,,,,no show\n10/12/2026,Rex,Ann,Nail trim,12,,card,\n"))
    today = TODAY.replace(year=2026, month=12, day=14)
    ask = lambda q: w.ask(q, today)["rows"]  # noqa: E731
    assert ask("how much did i earn in december") == [[107]] and ask("how much was paid in cash") == [[85]]
    assert ask("how many full grooms have i done") == [[2]] and ask("how many no shows") == [["no show", 1, None]]
    assert [x[:2] for x in ask("which dog comes in the most")] == [["Rex", 3], ["Fido", 1]]
    assert ask("how many dogs did i do last week") == [[2]] and ask("how many tips did i get altogether") == [[5]]
    assert ask("how much has ann spent with me") == [[62]]


def test_invoices_and_expenses_in_one_workbook():
    w = open_(("invoices.csv", "Date sent,Invoice,Client,What for,Amount,VAT,Total,Due,Paid on\n01/10/2026,1,Ann,Logo,100,20,120,31/10/2026,11/10/2026\n"
                               "01/11/2026,2,Bo,Site,200,40,240,30/11/2026,21/11/2026\n01/12/2026,3,Bo,Site,50,10,60,31/12/2026,\n"),
              ("expenses.csv", "Date,Item,Category,Cost,Paid by\n03/11/2026,Adobe,Software,30,card\n05/12/2026,Ink,Supplies,12,cash\n"))
    today = TODAY.replace(year=2026, month=12, day=20)
    assert w.ask("how much did i spend on software", today)["rows"] == [[30]]
    assert w.ask("what's my profit this year after expenses", today)["rows"][0] == ["Left after expenses", 308]
    assert w.ask("how long do clients usually take to pay me?", today)["rows"] == [[15, 2, 0]]
    assert [x[:2] for x in w.ask("who pays the slowest", today)["rows"]] == [["Bo", 20], ["Ann", 10]]


def test_the_button_never_hides_what_was_left_out():
    w = open_(("sales.csv", "Date,Product,Kind,Customer,Qty,Total\n13/12/2026,Mug,Product,Ann,1,10\n14/12/2026,Repair,Service,Bo,1,50\n14/12/2026,Cup,Product,Bo,2,8\n"))
    a = w.ask("how much did harlequin bring in", TODAY)
    assert a["status"] == "refuse" and "changes the question to: Sales" in a["message"]
    a = w.ask("how much did harlequin quagmire hotel buy last quarter", TODAY)
    assert a["status"] == "refuse" and "changes the question" not in a["message"]
    assert w.ask("how much are product sales compared to services?", TODAY)["rows"] == [["Service", 50, 1], ["Product", 18, 3]]


def test_no_customer_column_is_no_crash():
    w = open_(("sales.csv", "Date,Receipt,Product,Qty,Total\n13/12/2026,1,Mug,1,10\n14/12/2026,2,Cup,2,8\n14/12/2026,2,Mug,1,12\n"))
    a = w.ask("what's the average spend per customer in december", TODAY.replace(year=2026, month=12, day=20))
    assert a["rows"] == [[15]] and any("doesn't say who bought" in x for x in a["assumptions"])


def test_an_amount_is_never_answered_with_a_count():
    w = open_(("diary.csv", "Date,Dog,Owner,Service,Price,Paid\n01/12/2026,Rex,Ann,Full groom,40,cash\n08/12/2026,Fido,Bo,Full groom,45,card\n09/12/2026,Rex,Ann,Nail trim,15,cash\n"))
    a = w.ask("how much do I make per dog on average", TODAY)
    assert a["status"] != "answer" or a["rows"] == [[50]]


def test_codes_pairs_and_the_same_day_a_week_apart():
    head = "Name,Created at,Financial Status,Total,Discount Code,Lineitem quantity,Lineitem name,Lineitem price,Billing Name\n"
    w = open_(("orders.csv", head + "#1,2026-12-12 10:00,paid,30,SAVE,1,Mug,10,Ann\n#1,,,,,2,Cup,10,\n#2,2026-12-19 10:00,paid,20,,1,Mug,10,Bo\n#2,,,,,1,Cup,10,\n#3,2026-12-19 11:00,paid,5,save,1,Pin,5,Bo\n"))
    today = TODAY.replace(year=2026, month=12, day=20)
    a = w.ask("how many orders used a discount code", today)
    assert "2 of 3" in a["reading"] and a["rows"][0][1:] == [2, 35]
    assert w.ask("which products sell together", today)["rows"] == [["Cup", "Mug", 2]]
    assert [x[1] for x in w.ask("did we do better this saturday than last saturday", today)["rows"]] == [25, 30]
    assert w.ask("how much postage did I charge", today)["status"] == "refuse"


def test_a_coupon_on_every_order_is_still_not_the_order_number():
    head = "Name,Created at,Financial Status,Total,Discount Code,Lineitem quantity,Lineitem name,Lineitem price,Billing Name\n"
    code = {1: "B", 2: "B", 3: "B", 4: "B", 5: "B", 6: "C6", 7: "C7", 8: "C8", 9: "C9", 10: "C10", 11: "C11", 12: "C12"}
    row = lambda n: f"#{n},2026-12-{n:02d} 10:00,paid,20,{code[n]},2,Mug,10,Buyer{n}\n"  # noqa: E731
    w = open_(("orders_1.csv", head + "".join(map(row, range(1, 11)))), ("orders_2.csv", head + "".join(map(row, range(5, 13)))))
    assert w.ask("how many orders", TODAY.replace(year=2026, month=12, day=20))["rows"] == [[12]]
