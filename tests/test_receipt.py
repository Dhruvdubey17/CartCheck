from datetime import date

from cartcheck.receipt import LineItem, Receipt, check_total, dollars


def make_receipt(prices: list[int], total_cents: int, tax_cents: int = 0) -> Receipt:
    lines = [LineItem(name=f"item {i}", price_cents=price) for i, price in enumerate(prices)]
    return Receipt(
        chain="Market Basket",
        branch="Somerville",
        bought_on=date(2026, 12, 1),
        lines=lines,
        tax_cents=tax_cents,
        total_cents=total_cents,
    )


def test_a_receipt_whose_lines_add_up_to_the_total_checks_out():
    assert check_total(make_receipt([299, 118, 449], total_cents=866))


def test_a_receipt_missing_a_line_is_rejected():
    assert not check_total(make_receipt([299, 118], total_cents=866))


def test_tax_counts_toward_the_total():
    assert check_total(make_receipt([1000, 500], total_cents=1594, tax_cents=94))


def test_a_two_cent_rounding_gap_passes():
    assert check_total(make_receipt([299, 118], total_cents=419))


def test_a_three_cent_gap_fails():
    assert not check_total(make_receipt([299, 118], total_cents=420))


def test_an_empty_receipt_is_rejected():
    assert not check_total(make_receipt([], total_cents=0))


def test_cents_print_as_dollars():
    assert dollars(1517) == "$15.17"
    assert dollars(5) == "$0.05"
    assert dollars(-100) == "-$1.00"
