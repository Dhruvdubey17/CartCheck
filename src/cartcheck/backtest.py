"""Backtests the models on the public data, measures reading on labeled receipt images, and
writes results/*.json.

Run it with `cartcheck backtest`, or `cartcheck backtest reading` for the receipt images.
"""

import json
import math
import subprocess
from collections import defaultdict
from collections.abc import Callable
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
from cartcheck.db import connect
from cartcheck.match import match_items
from cartcheck.needs import Need, needs_this_week, next_shop_day
from cartcheck.plan import Person, Prices, Store, cheapest_plan
from cartcheck.prices import (
    Z_80,
    Level,
    fit_noise,
    fit_noises,
    kalman_step,
    load_bls_cents,
    load_sightings,
    predictive_variance,
    prices_at,
    sightings_through,
)
from cartcheck.read import MASKED_NUMBER, ask_for_receipt
from cartcheck.receipt import check_total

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


def percent_above_single_store(
    needs: list[Need],
    prices: Prices,
    stores: list[Store],
    person: Person,
) -> tuple[float, float] | None:
    """How much more, in percent, the plan costs than the cheapest single store: counting the
    person's time, as the plan does, and on groceries alone. None when the solver finds no plan.
    Raises ValueError when no store has a price for a needed item."""
    plan = cheapest_plan(
        needs, prices, stores, list(person.subscriptions), person.cents_per_hour, PLAN_STOPS
    )
    single = cheapest_plan(needs, prices, stores, [], person.cents_per_hour, 1)
    if plan is None or single is None:
        return None
    # The plan may spend more on groceries to save a long trip, so the fair comparison counts time.
    plan_cost = plan.total_cents + plan.time_cents
    single_cost = single.total_cents + single.time_cents
    with_time = 100 * (plan_cost - single_cost) / single_cost
    groceries_alone = 100 * (plan.total_cents - single.total_cents) / single.total_cents
    return with_time, groceries_alone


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

    household = Person("household", shop_day, (), cents_per_hour)
    nothing_due = unpriced = failures = items_planned = 0
    differences = []
    for person_id, last_day in households:
        on = last_day + timedelta(days=1)
        bought = {
            item_id: people[person_id] for item_id, people in days.items() if person_id in people
        }
        needs = needs_this_week(
            con, person_id, bought, priors, catalog, next_shop_day(on, shop_day), last_day
        )
        if not needs:
            nothing_due += 1
            continue
        prices = prices_at(
            [need.item_id for need in needs],
            [(store.chain, store.branch) for store in stores],
            on,
            sightings_through(sightings, last_day),
            noises,
            bls_cents,
        )
        try:
            difference = percent_above_single_store(needs, prices, stores, household)
        except ValueError:
            unpriced += 1
            continue
        if difference is None:
            failures += 1
            continue
        items_planned += len(needs)
        with_time, _ = difference
        differences.append(with_time)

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


RECEIPT_DAYS = """
SELECT r.person_id, r.bought_on FROM receipts r JOIN people p ON p.id = r.person_id
WHERE p.name = $name
ORDER BY r.bought_on
"""


def backtest_savings(
    con: duckdb.DuckDBPyConnection,
    public: duckdb.DuckDBPyConnection,
    catalog: dict[str, CatalogItem],
    people: list[Person],
    stores: list[Store],
) -> dict:
    """Plans the week as of the day after each saved receipt from the 10th on, for each person
    with 10 or more, from data up to that receipt's day. Compares each plan's cost with the
    cheapest single store's, counting time and on groceries alone, on the items some store has a
    price for."""
    public_days = purchase_days(public)
    everyone_days = purchase_days(con)
    sightings = load_sightings(con, catalog)
    noises = fit_noises(load_sightings(public, catalog), list(catalog))
    bls_cents = load_bls_cents(public, catalog)

    planned = too_few = baskets = nothing_due = unpriced = left_out = failures = items_planned = 0
    cheaper, cheaper_groceries = [], []
    for person in people:
        receipts = con.execute(RECEIPT_DAYS, {"name": person.name}).fetchall()
        if len(receipts) < MIN_BASKETS:
            too_few += 1
            continue
        planned += 1
        person_id = receipts[0][0]
        for _, last_day in receipts[MIN_BASKETS - 1 :]:
            baskets += 1
            on = last_day + timedelta(days=1)
            # Everyone's purchases as they stood on that day.
            known = {
                item_id: {
                    p: [bought for bought in days if bought[0] <= last_day]
                    for p, days in by_person.items()
                }
                for item_id, by_person in everyone_days.items()
            }
            bought = {
                item_id: by_person[person_id]
                for item_id, by_person in known.items()
                if by_person.get(person_id) and item_id in catalog
            }
            # As in cartcheck needs: each prior pools dunnhumby households and people here.
            priors = fit_priors(
                {
                    item_id: [
                        days_per_pack(days)
                        for source in (public_days, known)
                        for days in source.get(item_id, {}).values()
                    ]
                    for item_id in bought
                }
            )
            next_shop = next_shop_day(on, person.shop_day)
            needs = needs_this_week(con, person_id, bought, priors, catalog, next_shop, last_day)
            if not needs:
                nothing_due += 1
                continue
            prices = prices_at(
                [need.item_id for need in needs],
                [(store.chain, store.branch) for store in stores],
                on,
                sightings_through(sightings, last_day),
                noises,
                bls_cents,
            )
            # An item no store has a price for can't be compared, so both plans leave it out.
            priced = [need for need in needs if any(item == need.item_id for item, _ in prices)]
            if len(priced) < len(needs):
                unpriced += 1
                left_out += len(needs) - len(priced)
            if not priced:
                continue
            difference = percent_above_single_store(priced, prices, stores, person)
            if difference is None:
                failures += 1
                continue
            items_planned += len(priced)
            with_time, groceries_alone = difference
            # 0 - x and not -x, so no difference is saved as 0.0 and not -0.0.
            cheaper.append(0 - with_time)
            cheaper_groceries.append(0 - groceries_alone)

    return {
        "label": "synthetic receipts, not real baskets",
        "people": planned,
        "people_under_10_receipts": too_few,
        "stores": len(stores),
        "baskets": baskets,
        "baskets_with_a_plan": len(cheaper),
        "baskets_with_nothing_due": nothing_due,
        "baskets_with_an_unpriced_item": unpriced,
        "items_left_out_unpriced": left_out,
        "solver_failures": failures,
        "items_planned": items_planned,
        "percent_cheaper_than_single_store": {
            "mean": round(mean(cheaper), 3) if cheaper else None,
            "median": round(median(cheaper), 3) if cheaper else None,
        },
        "percent_cheaper_on_groceries_alone": {
            "mean": round(mean(cheaper_groceries), 3) if cheaper_groceries else None,
            "median": round(median(cheaper_groceries), 3) if cheaper_groceries else None,
        },
    }


def share(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def backtest_reading(
    receipts_dir: Path,
    catalog: dict[str, CatalogItem],
    read_text: Callable[[Path], str],
    ask_model: Callable[[str, dict], str],
) -> dict:
    """Reads every image listed in receipts_dir/truth.json and scores what was read against it.

    A read line is correct when an unclaimed truth line on its receipt has the same price and
    quantity. Names aren't compared, because OCR spells them differently from the print.
    """
    truth = json.loads((receipts_dir / "truth.json").read_text())
    product_ids = json.loads((receipts_dir / "product_ids.json").read_text())
    cache = connect(":memory:")  # an empty name cache, as on a first cartcheck add

    read = saved = truth_lines = read_lines = correct = 0
    scored_for_staple = right_staple = violations = 0
    for entry in truth:
        try:
            receipt = ask_for_receipt(read_text(receipts_dir / entry["file"]), ask_model)
        except ValueError:
            continue
        read += 1
        truth_lines += len(entry["lines"])
        read_lines += len(receipt.lines)
        unclaimed = list(entry["lines"])
        twins = []  # the truth line each read line matched, or None
        for line in receipt.lines:
            key = (line.price_cents, line.quantity)
            twin = next((t for t in unclaimed if (t["price_cents"], t["quantity"]) == key), None)
            if twin is not None:
                unclaimed.remove(twin)
                correct += 1
            twins.append(twin)

        if not check_total(receipt):
            continue
        saved += 1
        names = [line.name for line in receipt.lines]
        item_ids = match_items(names, receipt.chain, catalog, ask_model, cache)
        for name, twin, item_id in zip(names, twins, item_ids, strict=True):
            violations += bool(
                # A cash receipt has no card digits, only the other two checks.
                (entry["card_last4"] is not None and entry["card_last4"] in name)
                or sum(char.isdigit() for char in name) >= 8
                or MASKED_NUMBER.search(name)
            )
            if twin is not None:
                scored_for_staple += 1
                right_staple += item_id == product_ids[twin["product"]]

    return {
        "label": "synthetic receipts made without knowledge of the parser, not real receipts",
        "receipts": len(truth),
        "receipts_read": read,
        "receipts_saved": saved,
        "truth_lines": truth_lines,
        "read_lines": read_lines,
        "correct_lines": correct,
        "total_checks_share": share(saved, len(truth)),
        "line_precision": share(correct, read_lines),
        "line_recall": share(correct, truth_lines),
        "saved_lines_scored_for_staple": scored_for_staple,
        "right_staple_share": share(right_staple, scored_for_staple),
        "redaction_violations": violations,
    }


def write_result(results_dir: Path, name: str, numbers: dict) -> None:
    """Writes results_dir/<name>.json with the commit and the date."""
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    stamp = {"commit": commit, "date": date.today().isoformat()}
    results_dir.mkdir(exist_ok=True)
    (results_dir / f"{name}.json").write_text(json.dumps(numbers | stamp, indent=2) + "\n")


def write_results(
    con: duckdb.DuckDBPyConnection,
    results_dir: Path,
    minutes_per_stop: list[int],
    cents_per_hour: int,
    shop_day: str,
) -> None:
    """Runs the public backtests and writes cycles.json, prices.json and plan.json."""
    results = {
        "cycles": backtest_cycles(con),
        "prices": backtest_prices(con),
        "plan": backtest_plan(con, load_catalog(), minutes_per_stop, cents_per_hour, shop_day),
    }
    for name, numbers in results.items():
        write_result(results_dir, name, numbers)
