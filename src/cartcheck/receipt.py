"""Receipt records as the model must return them, and the check that a receipt's lines add up."""

from datetime import date

from pydantic import BaseModel, ConfigDict

# Rounding on per-pound items can leave a cent or two between the lines and the printed total.
TOTAL_TOLERANCE_CENTS = 2


class LineItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    quantity: int = 1
    size: str = ""
    price_cents: int
    on_sale: bool = False


class Receipt(BaseModel):
    model_config = ConfigDict(frozen=True)

    chain: str
    branch: str
    bought_on: date
    lines: list[LineItem]
    tax_cents: int = 0
    total_cents: int


def check_total(receipt: Receipt) -> bool:
    if not receipt.lines:
        return False
    lines_and_tax = sum(line.price_cents for line in receipt.lines) + receipt.tax_cents
    return abs(lines_and_tax - receipt.total_cents) <= TOTAL_TOLERANCE_CENTS
