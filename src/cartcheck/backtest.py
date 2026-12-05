"""Backtests the models on the public data in data/public.duckdb and writes results/*.json.

Run it with `cartcheck backtest`.
"""

import json
import math
import subprocess
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, median

import duckdb

from cartcheck.catalog import CatalogItem, load_catalog
from cartcheck.cycles import (
    days_per_pack,
    fit_priors,
    population_prior,
    predict_run_out,
    purchase_days,
)
from cartcheck.needs import needs_this_week, next_shop_day
from cartcheck.plan import Store, cheapest_plan
from cartcheck.prices import (
    Z_80,
    Level,
    Sightings,
    fit_noise,
    fit_noises,
    kalman_step,
    load_bls_cents,
    load_sightings,
    predictive_variance,
    prices_at,
)

MIN_PURCHASE_DAYS = 4  # two gaps to learn from and one to hold out
HALFWAY = date(2017, 7, 1)  # prices fit q and r before this day and are scored from it on

MIN_BASKETS = 10  # as many as a person needs before CartCheck plans for them
PLAN_STOPS = 2  # the command line's default --max-stops

# Price per pack follows one product, so rows without a size count too. Repeat sightings of a
# product at a store on one day become one, at their median.
REGULAR_PACK_PRICES = """
SELECT p.item_id, p.raw_name, r.branch, r.bought_on, median(p.price_cents / p.quantity)
FROM purchases p JOIN receipts r ON r.id = p.receipt_id
WHERE NOT p.on_sale AND p.price_cents > 0
GROUP BY ALL
ORDER BY ALL
"""


def backtest_cycles(con: duckdb.DuckDBPyConnection) -> dict:
    """Holds out each household's last gap per item and scores the model and two simple rules."""
    errors = {"model": [], "last_gap": [], "average_gap": []}
    inside = 0
    households = set()
    items = skipped = 0
    for people in purchase_days(con).values():
        scored = {p: bought for p, bought in people.items() if len(bought) >= MIN_PURCHASE_DAYS}
        if not scored:
            continue
        # The prior learns from every gap except the ones being predicted.
        training = [days_per_pack(b[:-1] if p in scored else b) for p, b in people.items()]
        try:
            prior = population_prior(training)
        except ValueError:
            skipped += 1
            continue
        items += 1
        for person, bought in scored.items():
            *before, (last_day, _) = bought
            start, packs = before[-1]
            actual = (last_day - start).days
            gaps = days_per_pack(before)
            run_out = predict_run_out(before, prior)
            errors["model"].append(abs((run_out.median - last_day).days))
            errors["last_gap"].append(abs(gaps[-1] * packs - actual))
            errors["average_gap"].append(abs(mean(gaps) * packs - actual))
            inside += run_out.low <= last_day <= run_out.high
            households.add(person)

    held_out = len(errors["model"])
    return {
        "households": len(households),
        "items": items,
        "items_skipped": skipped,
        "held_out_gaps": held_out,
        "mae_days": {rule: round(mean(values), 3) for rule, values in errors.items()},
        "range_80_coverage": round(inside / held_out, 3),
    }


def backtest_prices(con: duckdb.DuckDBPyConnection) -> dict:
    """Predicts each regular price per (product, store) from HALFWAY on, from the ones before it.

    Scores the filter's one-step-ahead level against "same as last seen".
    """
    by_item = defaultdict(dict)  # item -> (product, store) -> [(day, log cents per pack)], by day
    for item, product, store, day, cents in con.execute(REGULAR_PACK_PRICES).fetchall():
        by_item[item].setdefault((product, store), []).append((day, math.log(cents)))

    errors = {"model": [], "last_seen": []}
    inside = 0
    products, stores = set(), set()
    items = skipped = 0
    for histories in by_item.values():
        # The fit sees only the first half, so it never sees a price it is scored on.
        first_half = [[s for s in sightings if s[0] < HALFWAY] for sightings in histories.values()]
        try:
            noise = fit_noise(first_half)
        except ValueError:
            skipped += 1
            continue
        items += 1
        for (product, store), sightings in histories.items():
            (first_day, last_price), *rest = sightings
            level = Level(mean=last_price, variance=noise.r, last_seen=first_day)
            for day, log_price in rest:
                if day >= HALFWAY:
                    actual = math.exp(log_price)
                    errors["model"].append(abs(math.exp(level.mean) - actual) / actual)
                    errors["last_seen"].append(abs(math.exp(last_price) - actual) / actual)
                    half_width = Z_80 * math.sqrt(predictive_variance(level, day, noise))
                    inside += abs(log_price - level.mean) <= half_width
                    products.add(product)
                    stores.add(store)
                level = kalman_step(level, day, log_price, noise)
                last_price = log_price

    predictions = len(errors["model"])
    return {
        "items": items,
        "items_skipped": skipped,
        "products": len(products),
        "stores": len(stores),
        "predictions": predictions,
        "mape_percent": {rule: round(100 * mean(values), 3) for rule, values in errors.items()},
        "range_80_coverage": round(inside / predictions, 3),
    }


BUSIEST_STORES = """
SELECT branch FROM receipts GROUP BY branch ORDER BY count(*) DESC, branch LIMIT $stores
"""

# Each household with enough baskets at the given stores, and the day of its last basket.
HOUSEHOLDS_AT = """
SELECT person_id, max(bought_on) FROM receipts
GROUP BY person_id
HAVING count(*) FILTER (WHERE list_contains($branches, branch)) >= $min_baskets
ORDER BY person_id
"""


def sightings_before(sightings: Sightings, day: date) -> Sightings:
    """Only the sightings from before the day, so no price comes from a household's future."""
    kept = {}
    for item_id, stores in sightings.items():
        for store, history in stores.items():
            earlier = [sighting for sighting in history if sighting[0] < day]
            if earlier:
                kept.setdefault(item_id, {})[store] = earlier
    return kept


def backtest_plan(
    con: duckdb.DuckDBPyConnection,
    catalog: dict[str, CatalogItem],
    minutes_per_stop: list[int],
    cents_per_hour: int,
    shop_day: str,
) -> dict:
    """Runs needs and the plan for each household on the day after its last basket, at the busiest
    stores, one per minutes_per_stop value. One chain and no delivery, so it checks that the
    pipeline runs end to end and says nothing about savings."""
    branches = [
        branch
        for (branch,) in con.execute(BUSIEST_STORES, {"stores": len(minutes_per_stop)}).fetchall()
    ]
    stores = [
        Store("dunnhumby", branch, minutes)
        for branch, minutes in zip(branches, minutes_per_stop, strict=True)
    ]
    households = con.execute(
        HOUSEHOLDS_AT, {"branches": branches, "min_baskets": MIN_BASKETS}
    ).fetchall()

    # Fit once for everyone. Each household's own purchases are part of its priors.
    days = purchase_days(con)
    priors = fit_priors(
        {item_id: [days_per_pack(b) for b in people.values()] for item_id, people in days.items()}
    )
    sightings = load_sightings(con, catalog)
    noises = fit_noises(sightings, list(catalog))
    bls_cents = load_bls_cents(con, catalog)

    nothing_due = unpriced = failures = items_planned = 0
    differences = []
    for person_id, last_day in households:
        on = last_day + timedelta(days=1)
        bought = {
            item_id: people[person_id] for item_id, people in days.items() if person_id in people
        }
        needs = needs_this_week(
            con, person_id, bought, priors, catalog, next_shop_day(on, shop_day)
        )
        if not needs:
            nothing_due += 1
            continue
        prices = prices_at(
            [need.item_id for need in needs],
            [(store.chain, store.branch) for store in stores],
            on,
            sightings_before(sightings, on),
            noises,
            bls_cents,
        )
        try:
            plan = cheapest_plan(needs, prices, stores, [], cents_per_hour, PLAN_STOPS)
            single = cheapest_plan(needs, prices, stores, [], cents_per_hour, 1)
        except ValueError:
            unpriced += 1
            continue
        if plan is None or single is None:
            failures += 1
            continue
        items_planned += len(needs)
        differences.append(100 * (plan.total_cents - single.total_cents) / single.total_cents)

    return {
        "label": "pipeline check on dunnhumby households, not a savings claim",
        "stores": len(stores),
        "households_tried": len(households),
        "households_with_a_plan": len(differences),
        "households_with_nothing_due": nothing_due,
        "households_with_an_unpriced_item": unpriced,
        "items_planned": items_planned,
        "solver_failures": failures,
        "difference_from_single_store_percent": {
            "mean": round(mean(differences), 3) if differences else None,
            "median": round(median(differences), 3) if differences else None,
        },
    }


def write_results(
    con: duckdb.DuckDBPyConnection,
    results_dir: Path,
    minutes_per_stop: list[int],
    cents_per_hour: int,
    shop_day: str,
) -> None:
    """Runs every backtest and writes cycles.json, prices.json and plan.json, each with the commit
    and the date."""
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    stamp = {"commit": commit, "date": date.today().isoformat()}
    results = {
        "cycles": backtest_cycles(con),
        "prices": backtest_prices(con),
        "plan": backtest_plan(con, load_catalog(), minutes_per_stop, cents_per_hour, shop_day),
    }
    results_dir.mkdir(exist_ok=True)
    for name, numbers in results.items():
        (results_dir / f"{name}.json").write_text(json.dumps(numbers | stamp, indent=2) + "\n")
