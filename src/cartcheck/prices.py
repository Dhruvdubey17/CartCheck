"""Estimates today's price of a staple at a store from everyone's regular-price sightings.

Gives back the price in cents with an 80% range, where it came from, and when it was last seen.
"""

import math
from dataclasses import dataclass
from datetime import date

import duckdb
import numpy as np
from scipy.optimize import minimize

from cartcheck.catalog import CatalogItem
from cartcheck.units import Size, parse_size, unit_price_cents

Z_80 = 1.2816  # an 80% range runs from the 10th to the 90th percentile of a normal
MIN_REPEAT_SIGHTINGS = 10  # two parameters need more than a handful of prediction errors

# Sale prices never enter the level: a sale says little about next week's shelf price.
REGULAR_PRICES = """
SELECT p.item_id, r.chain, r.branch, r.bought_on, p.price_cents, p.quantity,
       p.size_amount, p.size_unit
FROM purchases p JOIN receipts r ON r.id = p.receipt_id
WHERE NOT p.on_sale
ORDER BY r.bought_on
"""

LATEST_BLS = "SELECT series, arg_max(price_cents, month) FROM bls_prices GROUP BY series"


@dataclass(frozen=True)
class Noise:
    q: float  # how far the log price drifts per day (variance)
    r: float  # how far one sighting strays from the level (variance)


@dataclass(frozen=True)
class Level:
    mean: float  # log cents per catalog unit
    variance: float
    last_seen: date


# item id -> (chain, branch) -> [(day, log cents per catalog unit)], by day, regular prices only
type Sightings = dict[str, dict[tuple[str, str], list[tuple[date, float]]]]


@dataclass(frozen=True)
class Price:
    cents: int  # per catalog unit
    low_cents: int  # 10th percentile
    high_cents: int  # 90th percentile
    source: str
    last_seen: date | None


def load_sightings(con: duckdb.DuckDBPyConnection, catalog: dict[str, CatalogItem]) -> Sightings:
    sightings = {}
    for item_id, chain, branch, day, cents, packs, amount, unit in con.execute(
        REGULAR_PRICES
    ).fetchall():
        if item_id not in catalog:
            continue
        size = Size(amount, unit) if unit else None
        per_unit = unit_price_cents(cents, packs, size, catalog[item_id].unit)
        # No size in the catalog's unit, a freebie or a refund.
        if per_unit is None or per_unit <= 0:
            continue
        stores = sightings.setdefault(item_id, {})
        stores.setdefault((chain, branch), []).append((day, math.log(per_unit)))
    return sightings


def sightings_through(sightings: Sightings, day: date) -> Sightings:
    """Only the sightings up to and including the day, so a price never comes from later on."""
    kept = {}
    for item_id, stores in sightings.items():
        for store, history in stores.items():
            earlier = [sighting for sighting in history if sighting[0] <= day]
            if earlier:
                kept.setdefault(item_id, {})[store] = earlier
    return kept


def load_bls_cents(
    con: duckdb.DuckDBPyConnection, catalog: dict[str, CatalogItem]
) -> dict[str, int]:
    """The latest BLS U.S. average price of each item, in cents per catalog unit."""
    latest = dict(con.execute(LATEST_BLS).fetchall())
    return {
        item.id: unit_price_cents(latest[item.bls_series], 1, parse_size(item.bls_size), item.unit)
        for item in catalog.values()
        if item.bls_series in latest
    }


def predictive_variance(level: Level, day: date, noise: Noise) -> float:
    """How far a sighting on this day may land from the level: drift since last seen, plus noise."""
    return level.variance + noise.q * (day - level.last_seen).days + noise.r


def kalman_step(level: Level, day: date, log_price: float, noise: Noise) -> Level:
    variance = level.variance + noise.q * (day - level.last_seen).days
    gain = variance / (variance + noise.r)
    return Level(
        mean=level.mean + gain * (log_price - level.mean),
        variance=variance * (1 - gain),
        last_seen=day,
    )


def run_filter(sightings: list[tuple[date, float]], noise: Noise) -> Level:
    """Runs the filter over sightings sorted by day, starting at the first one."""
    (first_day, first), *rest = sightings
    level = Level(mean=first, variance=noise.r, last_seen=first_day)
    for day, log_price in rest:
        level = kalman_step(level, day, log_price, noise)
    return level


def negative_log_likelihood(
    log_noise: np.ndarray, histories: list[list[tuple[date, float]]]
) -> float:
    """Scores each sighting after a branch's first against the level predicted just before it."""
    noise = Noise(*np.exp(log_noise))
    total = 0.0
    for (first_day, first), *rest in histories:
        level = Level(mean=first, variance=noise.r, last_seen=first_day)
        for day, log_price in rest:
            spread = predictive_variance(level, day, noise)
            total += 0.5 * (np.log(spread) + (log_price - level.mean) ** 2 / spread)
            level = kalman_step(level, day, log_price, noise)
    return total


def fit_noise(histories: list[list[tuple[date, float]]]) -> Noise:
    """Fits q and r for one item by maximum likelihood, pooled across its branches."""
    histories = [sightings for sightings in histories if sightings]
    repeats = sum(len(sightings) - 1 for sightings in histories)
    if repeats < MIN_REPEAT_SIGHTINGS:
        raise ValueError(
            f"fitting q and r needs {MIN_REPEAT_SIGHTINGS} repeat sightings, got {repeats}"
        )
    # Bounds keep a variance from running off to zero when the data can't tell it apart from zero.
    fit = minimize(
        negative_log_likelihood,
        x0=[np.log(1e-4), np.log(1e-2)],
        args=(histories,),
        method="L-BFGS-B",
        bounds=[(-30, 2), (-30, 2)],
    )
    return Noise(*(float(value) for value in np.exp(fit.x)))


def fit_noises(sightings: Sightings, item_ids: list[str]) -> dict[str, Noise]:
    """q and r for each item. One with too few repeat sightings gets the median q and the median r
    of the items that could be fit."""
    fitted = {}
    for item_id in item_ids:
        try:
            fitted[item_id] = fit_noise(list(sightings.get(item_id, {}).values()))
        except ValueError:
            continue
    if not fitted:
        raise ValueError("No item has enough public price sightings. Run cartcheck fetch first.")
    median = Noise(
        q=float(np.median([noise.q for noise in fitted.values()])),
        r=float(np.median([noise.r for noise in fitted.values()])),
    )
    return {item_id: fitted.get(item_id, median) for item_id in item_ids}


def price_from_sightings(
    sightings: list[tuple[date, float]], today: date, noise: Noise, source: str
) -> Price:
    level = run_filter(sightings, noise)
    half_width = Z_80 * math.sqrt(predictive_variance(level, today, noise))
    return Price(
        cents=round(math.exp(level.mean)),
        low_cents=round(math.exp(level.mean - half_width)),
        high_cents=round(math.exp(level.mean + half_width)),
        source=source,
        last_seen=level.last_seen,
    )


def mean_log_price(history: list[tuple[date, float]]) -> float:
    return float(np.mean([log_price for _, log_price in history]))


def store_log_ratios(sightings: Sightings, store: tuple[str, str]) -> list[float]:
    """Item by item, how far this store's average sits from the other stores' average, in logs."""
    ratios = []
    for stores in sightings.values():
        others = [mean_log_price(h) for other, h in stores.items() if other != store]
        if store in stores and others:
            ratios.append(mean_log_price(stores[store]) - float(np.mean(others)))
    return ratios


def price_today(
    item_id: str,
    store: tuple[str, str],
    today: date,
    sightings: Sightings,
    noise: Noise,
    bls_cents: dict[str, int],
) -> Price | None:
    """Today's price from the first source that has data, in the order the sources are tried.

    1. this branch's sightings, 2. the chain's other branches pooled, 3. the store's price index
    times the item's average across stores, 4. the index times the item's BLS U.S. average price.
    None when no source applies.
    """
    seen = sightings.get(item_id, {})
    if store in seen:
        return price_from_sightings(seen[store], today, noise, "seen here")

    chain, _ = store
    at_chain = []
    for (other_chain, _), history in seen.items():
        if other_chain == chain:
            at_chain += history
    if at_chain:
        return price_from_sightings(sorted(at_chain), today, noise, f"seen at another {chain}")

    # The index is the median ratio, and the 80% range spans the 10th to 90th percentile ratio.
    # shortcut: a store sharing only a few items with others gets too narrow a range, widen it
    # once real receipts show how often that happens.
    ratios = store_log_ratios(sightings, store)
    if not ratios:
        return None
    if seen:
        base = float(np.mean([mean_log_price(history) for history in seen.values()]))
        source = "store index times the all-store average"
    elif item_id in bls_cents:
        base = math.log(bls_cents[item_id])
        source = "store index times the BLS U.S. average"
    else:
        return None
    low, index, high = np.percentile(ratios, [10, 50, 90])
    return Price(
        cents=round(math.exp(base + index)),
        low_cents=round(math.exp(base + low)),
        high_cents=round(math.exp(base + high)),
        source=source,
        last_seen=None,
    )


def prices_at(
    item_ids: list[str],
    stores: list[tuple[str, str]],
    today: date,
    sightings: Sightings,
    noises: dict[str, Noise],
    bls_cents: dict[str, int],
) -> dict[tuple[str, tuple[str, str]], Price]:
    """Today's price of each item at each store, for the pairs some source can price."""
    prices = {}
    for item_id in item_ids:
        for store in stores:
            price = price_today(item_id, store, today, sightings, noises[item_id], bls_cents)
            if price is not None:
                prices[item_id, store] = price
    return prices
