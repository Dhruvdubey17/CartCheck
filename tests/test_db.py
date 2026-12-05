from datetime import date

from cartcheck.db import connect, save_receipt
from cartcheck.receipt import LineItem, Receipt


def two_line_receipt(day: int) -> Receipt:
    return Receipt(
        chain="Market Basket",
        branch="400 Somerville Ave",
        bought_on=date(2026, 12, day),
        lines=[
            LineItem(name="GV EGGS LG 12CT", size="12CT", price_cents=299),
            LineItem(name="RAGU SAUCE", quantity=2, size="24 OZ", price_cents=558, on_sale=True),
        ],
        total_cents=857,
    )


def test_a_saved_receipt_reads_back_with_its_purchases():
    con = connect(":memory:")
    receipt_id = save_receipt(con, "dhruv", two_line_receipt(1), ["eggs", "pasta_sauce"])

    saved = con.execute(
        "SELECT chain, branch, bought_on, total_cents FROM receipts WHERE id = ?", [receipt_id]
    ).fetchone()
    assert saved == ("Market Basket", "400 Somerville Ave", date(2026, 12, 1), 857)

    purchases = con.execute(
        """SELECT item_id, raw_name, quantity, size_amount, size_unit, price_cents, on_sale
           FROM purchases WHERE receipt_id = ? ORDER BY item_id""",
        [receipt_id],
    ).fetchall()
    assert purchases == [
        ("eggs", "GV EGGS LG 12CT", 1, 12.0, "ct", 299, False),
        ("pasta_sauce", "RAGU SAUCE", 2, 1.5, "lb", 558, True),
    ]


def test_a_person_is_added_once_across_receipts():
    con = connect(":memory:")
    save_receipt(con, "dhruv", two_line_receipt(1), ["eggs", "pasta_sauce"])
    save_receipt(con, "dhruv", two_line_receipt(8), ["eggs", "pasta_sauce"])
    assert con.execute("SELECT count(*) FROM people").fetchone() == (1,)
    assert con.execute("SELECT count(DISTINCT person_id) FROM receipts").fetchone() == (1,)
    assert con.execute("SELECT count(*) FROM receipts").fetchone() == (2,)


def test_a_line_with_no_size_is_saved_without_one():
    con = connect(":memory:")
    receipt = two_line_receipt(1).model_copy(
        update={
            "lines": [LineItem(name="BANANA EACH", quantity=2, price_cents=46)],
            "total_cents": 46,
        }
    )
    receipt_id = save_receipt(con, "dhruv", receipt, ["bananas"])
    assert con.execute(
        "SELECT size_amount, size_unit FROM purchases WHERE receipt_id = ?", [receipt_id]
    ).fetchone() == (None, None)
