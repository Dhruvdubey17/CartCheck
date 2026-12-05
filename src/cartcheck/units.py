"""Turns a receipt size like 12CT, 1.5 LB or 64 FL OZ into an amount, and prices per unit."""

import re
from dataclasses import dataclass

# Each receipt unit as (how many base units it is, the base unit). Base units: ct, lb, gal.
UNITS = {
    "ct": (1, "ct"),
    "pk": (1, "ct"),
    "doz": (12, "ct"),
    "dz": (12, "ct"),
    "oz": (1 / 16, "lb"),
    "lb": (1, "lb"),
    "lbs": (1, "lb"),
    "floz": (1 / 128, "gal"),
    "gal": (1, "gal"),
    "ga": (1, "gal"),
    "qt": (1 / 4, "gal"),
    "pt": (1 / 8, "gal"),
    "l": (0.264172, "gal"),
    "ltr": (0.264172, "gal"),
}

# A number (12, 1.5, .5 or 1/2), an optional space or hyphen, then a unit that ends at a word boundary,
# so GALA APPLES and 2% MILK don't count as sizes.
SIZE_PATTERN = re.compile(
    r"(\d+/[1-9]\d*|\d*\.\d+|\d+)[\s-]*(fl\.?\s*oz|lbs|ltr|doz|gal|ga|oz|lb|ct|pk|dz|qt|pt|l)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Size:
    amount: float
    unit: str


def parse_size(text: str) -> Size | None:
    match = SIZE_PATTERN.search(text)
    if match is None:
        return None
    number, unit = match.groups()
    top, _, bottom = number.partition("/")
    amount = float(top) / float(bottom or 1)
    if amount == 0:
        return None
    per_unit, base_unit = UNITS[re.sub(r"[.\s]", "", unit.lower())]
    return Size(amount * per_unit, base_unit)


def unit_price_cents(
    line_price_cents: int, packs: int, size: Size | None, catalog_unit: str
) -> int | None:
    if size is None:
        size = Size(1, "ct")
    if size.unit == "lb" and catalog_unit == "gal":
        # Receipts print OZ for fluid ounces on drinks, and a fluid ounce of water weighs about one.
        size = Size(size.amount * 16 / 128, "gal")
    if size.unit != catalog_unit:
        return None
    return round(line_price_cents / (packs * size.amount))
