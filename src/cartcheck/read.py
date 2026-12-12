"""Reads a receipt image into a checked Receipt, using Apple Vision and then the local model.

The raw OCR text stays in memory. Only the Receipt's fields are ever saved.
"""

import re
import statistics
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import ollama
from pydantic import ValidationError

from cartcheck.receipt import Receipt, check_total, dollars

if TYPE_CHECKING:
    from PIL import Image

MODEL = "qwen3:4b"

PROMPT = """Read this grocery receipt and return it as JSON.
- lines: one entry per item bought. name: the item text as printed. quantity: how many packs, 1
  unless the row shows a count like "QTY 2". size: the size as printed, like 12CT, 32 OZ or
  2.14 LB, or "" if there is none. price_cents: the last price on the item's row, in whole cents
  (2.99 is 299). on_sale: true when the row ends in ON SALE.
- Skip payment, card, change, loyalty, rewards, tax summary, subtotal, total and cashier lines.
  They are not items.
- tax_cents: the sales tax charged, 0 if none. total_cents: the total paid.
- chain: the store's name. branch: the street address printed at the top.
- bought_on: the purchase date as YYYY-MM-DD. A two-digit year like 26 means 2026.

Receipt:
{text}"""

# A price as Vision reads it: 4.49, $4.49, or with the point read as a comma or followed by a space.
PRICE = r"\$?(\d+)[.,] ?(\d{2})"
# A price ending a row, maybe followed by a one-letter tax flag like F or T. One letter only,
# so a size like 7.25 OZ isn't taken for a price.
LAST_PRICE = re.compile(PRICE + r"(?: [A-Z])?$")
# A savings row ends in a price with a minus sign before or after it: 2.10-, -0.60 or - $1.20.
SAVINGS = re.compile(r"(?:- ?" + PRICE + "|" + PRICE + " ?-)$")

# A run of masking characters, as in VISA ************4821 or XXXXXXXXXXXX7710.
MASKED_NUMBER = re.compile(r"[X*#]{4,}", re.IGNORECASE)


# Phone photos of a receipt lie within a few degrees of straight.
TILTS = np.linspace(-3, 3, 61)


def find_tilt(image: Image.Image) -> float:
    """The angle in degrees, counterclockwise, that the receipt's text is turned by."""
    small = image.convert("L")
    small.thumbnail((400, 400))
    sharpness = []
    for tilt in TILTS:
        row_sums = np.asarray(small.rotate(-tilt, fillcolor=255), dtype=float).sum(axis=1)
        # Level text gives the sharpest steps between rows of ink and the gaps between them.
        # Steps, not plain variance, so light that fades down the page doesn't drown them out.
        sharpness.append((np.diff(row_sums) ** 2).sum())
    return float(TILTS[np.argmax(sharpness)])


# What Vision gives for each piece of text: (text, confidence, (x, y, width, height)), all 0 to 1,
# with y measured up from the bottom of the image.
Observation = tuple[str, float, tuple[float, float, float, float]]


def group_into_rows(observations: list[Observation]) -> str:
    """The receipt as text, one printed row per line, rows top to bottom, left to right in a row."""
    if not observations:
        return ""
    half_height = statistics.median(box[3] for _text, _confidence, box in observations) / 2
    top_first = sorted(observations, key=lambda seen: seen[2][1] + seen[2][3] / 2, reverse=True)

    rows: list[list[Observation]] = []
    row_centre = 0.0
    for seen in top_first:
        _x, y, _width, height = seen[2]
        centre = y + height / 2
        # A row is measured from its top piece, so a slow drift can't chain two rows together.
        if rows and row_centre - centre <= half_height:
            rows[-1].append(seen)
            continue
        rows.append([seen])
        row_centre = centre

    return "\n".join(
        " ".join(text for text, _confidence, _box in sorted(row, key=lambda seen: seen[2][0]))
        for row in rows
    )


def merge_price_rows(text: str) -> str:
    """The receipt text with each item on one row ending in what it cost: a count or weight row
    joins the name above it, and a savings row comes off the price above it."""
    rows: list[str] = []
    for row in text.splitlines():
        above = LAST_PRICE.search(rows[-1]) if rows else None
        count_or_weight, at, unit_and_paid = row.partition("@")
        paid = LAST_PRICE.search(unit_and_paid)
        if at and paid and rows and not above:
            # Only the price paid, and a weight in brackets, so the model can't take either
            # the unit price or the weight for the price.
            count_or_weight = count_or_weight.strip()
            if count_or_weight.isdigit():
                count_or_weight = f"QTY {count_or_weight}"
            else:
                count_or_weight = f"({count_or_weight})"
            rows[-1] += f" {count_or_weight} {paid[0]}"
            continue
        savings = SAVINGS.search(row)
        if savings and above:
            # The model is poor at sums, so the subtraction happens here.
            dollars_part, cents_part = [part for part in savings.groups() if part is not None]
            price = int(above[1]) * 100 + int(above[2])
            sale = price - int(dollars_part) * 100 - int(cents_part)
            if sale >= 0:
                start, end = above.span(1)[0], above.span(2)[1]
                last = rows[-1]
                rows[-1] = f"{last[:start]}{sale // 100}.{sale % 100:02d}{last[end:]} ON SALE"
                continue
        rows.append(row)
    return "\n".join(rows)


def read_text(image: Path) -> str:
    # Imported here because ocrmac, which brings Pillow, installs only on macOS.
    from ocrmac import ocrmac
    from PIL import Image

    photo = Image.open(image)
    # shortcut: undoes a turn of up to 3 degrees, not a photo taken at a slant or curled paper.
    # Group along each line's own slope if real photos show rows still split.
    level = photo.rotate(-find_tilt(photo), expand=True, fillcolor="white")
    return group_into_rows(ocrmac.OCR(level).recognize())


def ask_local_model(prompt: str, schema: dict) -> str:
    response = ollama.chat(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        format=schema,
        think=False,
        options={"temperature": 0},
    )
    return response.message.content


def ask_for_receipt(text: str, ask_model: Callable[[str, dict], str]) -> Receipt:
    """The receipt as the model read it, card lines dropped, total not yet checked."""
    answer = ask_model(PROMPT.format(text=merge_price_rows(text)), Receipt.model_json_schema())
    try:
        receipt = Receipt.model_validate_json(answer)
    except ValidationError as error:
        raise ValueError(f"the model's answer doesn't fit a receipt: {error}") from error

    # A card, account or loyalty number must never be saved, even if the model calls it an item.
    kept = [
        line
        for line in receipt.lines
        if sum(char.isdigit() for char in line.name) < 8 and not MASKED_NUMBER.search(line.name)
    ]
    return receipt.model_copy(update={"lines": kept})


def parse_receipt(text: str, ask_model: Callable[[str, dict], str]) -> Receipt:
    receipt = ask_for_receipt(text, ask_model)
    if not check_total(receipt):
        counted = sum(line.price_cents for line in receipt.lines) + receipt.tax_cents
        listed = "\n".join(f"  {line.name}  {dollars(line.price_cents)}" for line in receipt.lines)
        raise ValueError(
            f"lines and tax come to {dollars(counted)} but the receipt says "
            f"{dollars(receipt.total_cents)}:\n{listed}\n  tax  {dollars(receipt.tax_cents)}"
        )
    return receipt
