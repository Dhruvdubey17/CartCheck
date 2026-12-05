"""Backtests the models on the public data in data/public.duckdb and writes results/*.json.

Run it with `uv run python -m cartcheck.backtest`.
"""

import json
import math
import subprocess
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import mean

import duckdb

from cartcheck.cycles import days_per_pack, population_prior, predict_run_out
from cartcheck.prices import Z_80, Level, fit_noise, kalman_step, predictive_variance

MIN_PURCHASE_DAYS = 4  # two gaps to learn from and one to hold out
HALFWAY = date(2017, 7, 1)  # prices fit q and r before this day and are scored from it on

PURCHASE_DAYS = """
SELECT p.item_id, r.person_id, r.bought_on, sum(p.quantity)
FROM purchases p JOIN receipts r ON r.id = p.receipt_id
GROUP BY ALL
ORDER BY ALL
"""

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
    by_item = defaultdict(dict)  # item -> person -> [(day, packs)], one entry per day, sorted
    for item, person, day, packs in con.execute(PURCHASE_DAYS).fetchall():
        by_item[item].setdefault(person, []).append((day, int(packs)))

    errors = {"model": [], "last_gap": [], "average_gap": []}
    inside = 0
    households = set()
    items = skipped = 0
    for people in by_item.values():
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


if __name__ == "__main__":
    con = duckdb.connect("data/public.duckdb", read_only=True)
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    stamp = {"commit": commit, "date": date.today().isoformat()}
    Path("results").mkdir(exist_ok=True)
    for name, backtest in [("cycles", backtest_cycles), ("prices", backtest_prices)]:
        numbers = backtest(con) | stamp
        Path(f"results/{name}.json").write_text(json.dumps(numbers, indent=2) + "\n")
