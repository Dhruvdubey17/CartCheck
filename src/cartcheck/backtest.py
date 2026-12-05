"""Backtests the models on the public data in data/public.duckdb and writes results/*.json.

Run it with `uv run python -m cartcheck.backtest`.
"""

import json
import subprocess
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import mean

import duckdb

from cartcheck.cycles import days_per_pack, population_prior, predict_run_out

MIN_PURCHASE_DAYS = 4  # two gaps to learn from and one to hold out

PURCHASE_DAYS = """
SELECT p.item_id, r.person_id, r.bought_on, sum(p.quantity)
FROM purchases p JOIN receipts r ON r.id = p.receipt_id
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


if __name__ == "__main__":
    numbers = backtest_cycles(duckdb.connect("data/public.duckdb", read_only=True))
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    numbers |= {"commit": commit, "date": date.today().isoformat()}
    Path("results").mkdir(exist_ok=True)
    Path("results/cycles.json").write_text(json.dumps(numbers, indent=2) + "\n")
