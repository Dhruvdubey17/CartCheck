"""Turns one person's purchases and each item's prior into run-out predictions and this week's list.

Gives back each needed item with how many packs to buy, the amount in catalog units, and the
prediction it came from.
"""

import math
from dataclasses import dataclass
from datetime import date, timedelta

import duckdb

from cartcheck.catalog import CatalogItem
from cartcheck.cycles import Prior, RunOut, days_per_pack, predict_run_out, update

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

PACK_SIZES = """
SELECT p.item_id, p.size_amount, p.size_unit
FROM purchases p JOIN receipts r ON r.id = p.receipt_id
WHERE r.person_id = $person_id AND r.bought_on <= $through
ORDER BY r.bought_on
"""

LATEST_STILL_HAVE = """
SELECT item_id, max(checked_on) FROM still_have
WHERE person_id = $person_id AND checked_on <= $through
GROUP BY item_id
"""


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


def needs_this_week(
    con: duckdb.DuckDBPyConnection,
    person_id: int,
    bought: dict[str, list[tuple[date, int]]],
    priors: dict[str, Prior],
    catalog: dict[str, CatalogItem],
    next_shop: date,
    through: date,
) -> list[Need]:
    """This week's list from the items in bought (item -> [(day, packs)]) that have a prior.

    Pack sizes and "still have some" notes count only up to the day through.
    """
    known_by = {"person_id": person_id, "through": through}
    pack_sizes = {}
    for item_id, amount, unit in con.execute(PACK_SIZES, known_by).fetchall():
        if item_id in catalog:
            pack_sizes[item_id] = amount if unit == catalog[item_id].unit else None
    still_have = dict(con.execute(LATEST_STILL_HAVE, known_by).fetchall())

    needs = []
    for item_id, purchases in bought.items():
        if item_id not in priors:
            continue
        prior = priors[item_id]
        last_day = max(day for day, _ in purchases)
        # A "still have some" from before the last purchase was about the previous pack.
        checked_on = still_have.get(item_id)
        if checked_on is not None and checked_on <= last_day:
            checked_on = None
        run_out = predict_run_out(purchases, prior, checked_on)
        posterior = update(prior, days_per_pack(purchases))
        mean_days_per_pack = posterior.k * posterior.b / (posterior.a - 1)
        need = need_for(
            catalog[item_id], run_out, mean_days_per_pack, pack_sizes.get(item_id), next_shop
        )
        if need is not None:
            needs.append(need)
    return needs
