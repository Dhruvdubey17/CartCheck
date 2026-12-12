import json
import sys
from pathlib import Path

import numpy as np
import pytest

from cartcheck.read import (
    ask_for_receipt,
    ask_local_model,
    find_tilt,
    group_into_rows,
    merge_price_rows,
    parse_receipt,
    read_text,
)
from cartcheck.receipt import check_total

RECEIPTS = Path(__file__).parent / "fixtures" / "receipts"
CHAINS = ["market_basket", "trader_joes", "star_market", "whole_foods", "target"]


def fake_model(answer: str, prompts: list[str] | None = None):
    def ask_model(prompt: str, schema: dict) -> str:
        if prompts is not None:
            prompts.append(prompt)
        return answer

    return ask_model


def fixture_answer(chain: str) -> dict:
    return json.loads((RECEIPTS / f"{chain}.json").read_text())


@pytest.mark.parametrize("chain", CHAINS)
def test_a_good_receipt_from_each_chain_is_read(chain):
    text = (RECEIPTS / f"{chain}.txt").read_text()
    receipt = parse_receipt(text, fake_model(json.dumps(fixture_answer(chain))))
    assert receipt.lines
    assert check_total(receipt)


def test_the_prompt_carries_the_receipt_text_and_says_to_skip_card_lines():
    prompts = []
    text = (RECEIPTS / "market_basket.txt").read_text()
    parse_receipt(text, fake_model(json.dumps(fixture_answer("market_basket")), prompts))
    assert merge_price_rows(text) in prompts[0]
    assert "card" in prompts[0]


@pytest.mark.parametrize(
    "rows, joined",
    [
        ("DIGIORNO PEPPERONI 27.5 OZ\n2 @ 7.59 15.18", "DIGIORNO PEPPERONI 27.5 OZ QTY 2 15.18"),
        ("BANANAS\n1.92 1b @ 0.59 /1b 1.13", "BANANAS (1.92 1b) 1.13"),
        ("ORG CUCUMBERS\n2 @ 1.19 2.38 F", "ORG CUCUMBERS QTY 2 2.38 F"),
        ("KRAFT MAC&CHEESE 7.25 OZ\n4 @ 1.59 6.36", "KRAFT MAC&CHEESE 7.25 OZ QTY 4 6.36"),
    ],
)
def test_a_count_or_weight_row_joins_the_name_above_it_with_only_the_price_paid(rows, joined):
    assert merge_price_rows(rows) == joined


def test_a_count_row_under_an_item_that_already_has_its_price_stays_put():
    rows = "KRAFT MAC & CHEESE NF $4.47\n3 @ $1.49 ea"
    assert merge_price_rows(rows) == rows


@pytest.mark.parametrize(
    "item, savings, sale",
    [
        ("OSCAR MAYER BACON 16 OZ 6.59", "SC CARD SAVINGS 2.10-", "OSCAR MAYER BACON 16 OZ 4.49"),
        ("OSCAR MAYER BACON 16 OZ 6.59", "SC CARD SAVINGS 2. 10-", "OSCAR MAYER BACON 16 OZ 4.49"),
        ("ORG CUCUMBERS QTY 2 2.38 F", "PRIME MEMBER DEAL -0.60", "ORG CUCUMBERS QTY 2 1.78 F"),
        (
            "GG 85% GROUND BEEF NF $6.69",
            "Target Circle Deal - $1.20",
            "GG 85% GROUND BEEF NF $5.49",
        ),
    ],
)
def test_a_savings_row_comes_off_the_price_above_it(item, savings, sale):
    assert merge_price_rows(f"{item}\n{savings}\nCOKE 9.29") == f"{sale} ON SALE\nCOKE 9.29"


def test_a_weighed_item_with_savings_ends_on_its_price_after_savings():
    rows = "GROUND BEEF 85/15\n1.79 lb @ 7.59 / lb 13.59\nSC CARD SAVINGS 1.00-"
    assert merge_price_rows(rows) == "GROUND BEEF 85/15 (1.79 lb) 12.59 ON SALE"


def test_a_savings_row_bigger_than_the_price_above_stays_as_it_is():
    rows = "CILANTRO 0.99\nSC CARD SAVINGS 2.10-"
    assert merge_price_rows(rows) == rows


def test_a_model_answer_that_is_not_json_is_rejected():
    with pytest.raises(ValueError, match="doesn't fit a receipt"):
        parse_receipt("TOTAL 1.00", fake_model("Sure! Here is the receipt: {"))


def test_a_price_in_dollars_instead_of_cents_is_rejected():
    answer = fixture_answer("market_basket")
    answer["lines"][0]["price_cents"] = 2.99
    with pytest.raises(ValueError, match="doesn't fit a receipt"):
        parse_receipt("", fake_model(json.dumps(answer)))


@pytest.mark.parametrize(
    "name", ["VISA ************4821", "CARD NO: XXXXXXXXXXXX7710", "REF # 40211973352816"]
)
def test_a_card_or_account_number_slipped_in_as_an_item_is_dropped(name):
    answer = fixture_answer("market_basket")
    answer["lines"].append({"name": name, "price_cents": 0})
    receipt = parse_receipt("", fake_model(json.dumps(answer)))
    assert all(line.name != name for line in receipt.lines)
    assert len(receipt.lines) == 5


def test_a_total_that_does_not_match_is_rejected_with_the_lines_and_the_gap():
    answer = fixture_answer("market_basket")
    answer["total_cents"] = 1617
    with pytest.raises(ValueError) as error:
        parse_receipt("", fake_model(json.dumps(answer)))
    assert "$15.17" in str(error.value)
    assert "$16.17" in str(error.value)
    assert "GV EGGS LG 12CT" in str(error.value)


def test_the_read_lines_come_back_before_the_total_is_checked():
    answer = fixture_answer("market_basket")
    answer["total_cents"] = 1617
    answer["lines"].append({"name": "VISA ************4821", "price_cents": 0})
    receipt = ask_for_receipt("", fake_model(json.dumps(answer)))
    assert not check_total(receipt)
    assert len(receipt.lines) == 5


# Vision gives (text, confidence, (x, y, w, h)) with y from the bottom, and reads the name
# column before the price column.
NAMES = [
    ("MILK GAL", 0.95, (0.1, 0.80, 0.3, 0.02)),
    ("BANANAS", 0.95, (0.1, 0.77, 0.2, 0.02)),
    ("EGGS 12CT", 0.95, (0.1, 0.74, 0.3, 0.02)),
]


def prices(drop: float) -> list:
    return [
        ("3.69", 0.95, (0.7, 0.80 - drop, 0.1, 0.02)),
        ("1.13", 0.95, (0.7, 0.77 - drop, 0.1, 0.02)),
        ("2.99", 0.95, (0.7, 0.74 - drop, 0.1, 0.02)),
    ]


def test_names_and_prices_given_column_by_column_come_back_as_rows():
    text = group_into_rows(NAMES + prices(drop=0))
    assert text == "MILK GAL 3.69\nBANANAS 1.13\nEGGS 12CT 2.99"


def test_a_price_column_sitting_slightly_lower_still_joins_its_names():
    text = group_into_rows(NAMES + prices(drop=0.008))
    assert text == "MILK GAL 3.69\nBANANAS 1.13\nEGGS 12CT 2.99"


def draw_receipt():
    from PIL import Image, ImageDraw, ImageFont

    lines = (RECEIPTS / "market_basket.txt").read_text().splitlines()
    image = Image.new("RGB", (900, 60 + 44 * len(lines)), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=32)
    for row, line in enumerate(lines):
        draw.text((30, 30 + 44 * row), line, fill="black", font=font)
    return image


@pytest.mark.parametrize("angle", [-2.2, 0.0, 1.5])
def test_the_tilt_of_a_drawn_receipt_in_uneven_light_is_found_within_half_a_degree(angle):
    from PIL import Image

    tilted = np.asarray(draw_receipt().rotate(angle, expand=True, fillcolor="white"))
    # As in a photo, the light falls off down the page: the bottom is a third darker.
    shade = np.linspace(1.0, 0.67, tilted.shape[0])[:, None, None]
    photo = Image.fromarray((tilted * shade).astype(np.uint8))
    assert find_tilt(photo) == pytest.approx(angle, abs=0.5)


@pytest.mark.real_ocr
@pytest.mark.skipif(sys.platform != "darwin", reason="Apple Vision runs only on macOS")
def test_apple_vision_reads_a_tilted_drawn_receipt_back_into_rows(tmp_path):
    path = tmp_path / "receipt.png"
    draw_receipt().rotate(-1.5, expand=True, fillcolor="white").save(path)

    rows = read_text(path).upper().splitlines()
    for name, price in [("EGGS", "2.99"), ("MILK", "3.49"), ("BREAD", "1.99"), ("TOTAL", "15.17")]:
        assert any(name in row and price in row for row in rows), rows


@pytest.mark.real_model
def test_the_local_model_reads_fixture_receipt_text():
    text = (RECEIPTS / "market_basket.txt").read_text()
    receipt = parse_receipt(text, ask_local_model)
    assert check_total(receipt)
