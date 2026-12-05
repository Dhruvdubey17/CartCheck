import pytest

from cartcheck.units import Size, parse_size, unit_price_cents


@pytest.mark.parametrize(
    ("text", "amount", "unit"),
    [
        ("12CT", 12, "ct"),
        ("12 CT", 12, "ct"),
        ("18 ct", 18, "ct"),
        ("EGGS LG 12CT", 12, "ct"),
        ("6PK", 6, "ct"),
        ("12 PK", 12, "ct"),
        ("1 DOZ", 12, "ct"),
        ("2 DZ", 24, "ct"),
        ("32OZ", 2, "lb"),
        ("32 OZ", 2, "lb"),
        ("GRK YOGURT 32 OZ", 2, "lb"),
        ("8 oz", 0.5, "lb"),
        ("1.5 LB", 1.5, "lb"),
        ("1.5LB", 1.5, "lb"),
        ("2 LBS", 2, "lb"),
        ("3 lb bag", 3, "lb"),
        ("BANANAS 2.14 LB @ 0.59/LB", 2.14, "lb"),
        ("64FLOZ", 0.5, "gal"),
        ("64 FL OZ", 0.5, "gal"),
        ("52 FL. OZ", 52 / 128, "gal"),
        ("1 GAL", 1, "gal"),
        ("1 GA", 1, "gal"),
        ("3-LB BAG", 3, "lb"),
        ("MILK 2% 1 GAL", 1, "gal"),
        ("1/2 GAL", 0.5, "gal"),
        ("0.5 GAL", 0.5, "gal"),
        ("1 QT", 0.25, "gal"),
        ("1 PT", 0.125, "gal"),
        ("1 L", 0.264172, "gal"),
        ("1.75L", 1.75 * 0.264172, "gal"),
        ("2 LTR", 2 * 0.264172, "gal"),
    ],
)
def test_receipt_size_spellings_parse_to_an_amount_in_the_base_unit(text, amount, unit):
    size = parse_size(text)
    assert size.unit == unit
    assert size.amount == pytest.approx(amount)


@pytest.mark.parametrize(
    "text",
    ["", "0 GAL", "BANANAS", "ORGANIC", "2% MILK", "GALA APPLES", "TJ MANDARIN ORANGE CHICKEN"],
)
def test_a_string_with_no_size_gives_none(text):
    assert parse_size(text) is None


def test_unit_price_divides_the_line_price_by_the_amount_bought():
    assert unit_price_cents(598, packs=2, size=Size(12, "ct"), catalog_unit="ct") == 25


def test_unit_price_converts_ounces_to_pounds():
    assert unit_price_cents(449, packs=1, size=Size(2, "lb"), catalog_unit="lb") == 224


def test_ounces_on_a_liquid_are_read_as_fluid_ounces():
    # 64 OZ juice parses as 4 lb, but a gallon item means 64 fluid ounces.
    assert unit_price_cents(399, packs=1, size=Size(4, "lb"), catalog_unit="gal") == 798


def test_an_item_with_no_size_counts_as_one_when_sold_by_count():
    assert unit_price_cents(349, packs=1, size=None, catalog_unit="ct") == 349


def test_a_size_that_cannot_be_converted_gives_none():
    assert unit_price_cents(349, packs=1, size=None, catalog_unit="lb") is None
    assert unit_price_cents(349, packs=1, size=Size(12, "ct"), catalog_unit="gal") is None
