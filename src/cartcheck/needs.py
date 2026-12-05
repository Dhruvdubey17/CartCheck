"""Turns one person's run-out predictions into this week's list.

Gives back each needed item with how many packs to buy, the amount in catalog units, and the
prediction it came from.
"""

import math
from dataclasses import dataclass
from datetime import date, timedelta

from cartcheck.catalog import CatalogItem
from cartcheck.cycles import RunOut

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass(frozen=True)
class Need:
    item_id: str
    packs: int
    amount: float  # in the catalog unit
    run_out: RunOut


def next_shop_day(today: date, shop_day: str) -> date:
    return today + timedelta(days=(WEEKDAYS.index(shop_day) - today.weekday()) % 7)


def need_for(
    item: CatalogItem,
    run_out: RunOut,
    days_per_pack: float,
    pack_size: float | None,
    next_shop: date,
) -> Need | None:
    """None when the item lasts until the shop after next.

    pack_size is the person's most recent pack of the item in the catalog unit, None if unknown.
    """
    shop_after_next = next_shop + timedelta(days=7)
    if run_out.median >= shop_after_next:
        return None

    starts_using = max(run_out.median, next_shop)
    packs = math.ceil((shop_after_next - starts_using).days / days_per_pack)
    # The shelf life runs from the shop, and the old stock lasts until starts_using.
    shelf_life_left = item.shelf_life_days - (starts_using - next_shop).days
    packs = max(1, min(packs, math.floor(shelf_life_left / days_per_pack)))
    return Need(item.id, packs, packs * (pack_size or 1.0), run_out)
