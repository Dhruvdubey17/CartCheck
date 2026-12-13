import json
import math
from datetime import date, timedelta

import pytest

from cartcheck.backtest import (
    HALFWAY,
    backtest_cycles,
    backtest_plan,
    backtest_prices,
    backtest_reading,
    backtest_savings,
    percent_above_single_store,
)
from cartcheck.catalog import load_catalog
from cartcheck.cycles import RunOut, population_prior, predict_run_out
from cartcheck.db import connect
from cartcheck.needs import Need
from cartcheck.plan import Person, Store
from cartcheck.prices import Z_80, Price, fit_noise, predictive_variance, run_filter

START = date(2017, 1, 1)


def database_with(purchase_days: dict[tuple[int, str], list[int]]):
    """One receipt per purchase day, one pack each, days counted from START."""
    con = connect(":memory:")
    for (person, item), days in purchase_days.items():
        for day in days:
            receipt_id = con.execute(
                """INSERT INTO receipts (person_id, chain, branch, bought_on, total_cents)
                   VALUES ($person, 'dunnhumby', '1', $day, 100) RETURNING id""",
                {"person": person, "day": START + timedelta(days=day)},
            ).fetchone()[0]
            con.execute(
                "INSERT INTO purchases VALUES ($receipt_id, $item, 'x', 1, NULL, NULL, 100, false)",
                {"receipt_id": receipt_id, "item": item},
            )
    return con


def test_the_backtest_holds_out_each_last_gap_and_scores_the_model_against_both_rules():
    con = database_with(
        {
            (1, "eggs"): [0, 4, 10, 18],  # gaps 4 and 6, then 8 held out
            (2, "eggs"): [0, 10, 20, 30],  # gaps 10 and 10, then 10 held out
            (3, "eggs"): [0, 5, 12],  # too few days to be scored, but its gaps train the prior
            (1, "milk"): [0, 7, 14, 21],  # the only milk buyer, so milk has no prior
        }
    )

    result = backtest_cycles(con)

    prior = population_prior([[4.0, 6.0], [10.0, 10.0], [5.0, 7.0]])
    one = predict_run_out([(START + timedelta(days=d), 1) for d in (0, 4, 10)], prior)
    two = predict_run_out([(START + timedelta(days=d), 1) for d in (0, 10, 20)], prior)
    model_errors = [
        abs((one.median - START).days - 18),
        abs((two.median - START).days - 30),
    ]
    inside = (one.low <= START + timedelta(days=18) <= one.high) + (
        two.low <= START + timedelta(days=30) <= two.high
    )
    assert result["households"] == 2
    assert result["items"] == 1
    assert result["items_skipped"] == 1
    assert result["held_out_gaps"] == 2
    assert result["mae_days"]["last_gap"] == pytest.approx((2 + 0) / 2)
    assert result["mae_days"]["average_gap"] == pytest.approx((3 + 0) / 2)
    assert result["mae_days"]["model"] == pytest.approx(sum(model_errors) / 2, abs=1e-3)
    assert result["range_80_coverage"] == pytest.approx(inside / 2, abs=1e-3)


def database_with_prices(rows: list[tuple[str, str, str, date, int, int, bool]]):
    """One receipt per row: (item, product, store, day, line price in cents, packs, on sale)."""
    con = connect(":memory:")
    for item, product, store, day, cents, packs, on_sale in rows:
        receipt_id = con.execute(
            """INSERT INTO receipts (person_id, chain, branch, bought_on, total_cents)
               VALUES (1, 'dunnhumby', $store, $day, $cents) RETURNING id""",
            {"store": store, "day": day, "cents": cents},
        ).fetchone()[0]
        con.execute(
            """INSERT INTO purchases
               VALUES ($receipt_id, $item, $product, $packs, NULL, NULL, $cents, $on_sale)""",
            {
                "receipt_id": receipt_id,
                "item": item,
                "product": product,
                "packs": packs,
                "cents": cents,
                "on_sale": on_sale,
            },
        )
    return con


def test_the_price_backtest_fits_on_the_first_half_and_scores_each_later_regular_price():
    first_half = [100, 102, 99, 101, 103, 100, 98, 101, 104, 102, 100, 101]
    rows = [
        ("eggs", "p1", "1", START + timedelta(days=14 * i), cents, 1, False)
        for i, cents in enumerate(first_half)
    ]
    rows += [
        ("eggs", "p1", "1", date(2017, 7, 10), 100, 1, False),  # two sightings that day: 110
        ("eggs", "p1", "1", date(2017, 7, 10), 120, 1, False),
        ("eggs", "p1", "1", date(2017, 7, 24), 230, 2, False),  # 115 a pack
        ("eggs", "p1", "1", date(2017, 7, 31), 80, 1, True),  # a sale, never scored
        ("eggs", "p1", "1", date(2017, 8, 7), 112, 1, False),
        ("milk", "p2", "2", date(2017, 8, 1), 300, 1, False),  # nothing before HALFWAY to fit
        ("milk", "p2", "2", date(2017, 8, 8), 310, 1, False),
    ]

    result = backtest_prices(database_with_prices(rows))

    history = [(START + timedelta(days=14 * i), math.log(c)) for i, c in enumerate(first_half)]
    noise = fit_noise([history])
    later = [(date(2017, 7, 10), 110), (date(2017, 7, 24), 115), (date(2017, 8, 7), 112)]
    model_errors, inside = [], 0
    for day, cents in later:
        level = run_filter(history, noise)
        model_errors.append(abs(math.exp(level.mean) - cents) / cents)
        inside += abs(math.log(cents) - level.mean) <= Z_80 * math.sqrt(
            predictive_variance(level, day, noise)
        )
        history.append((day, math.log(cents)))
    assert all(day >= HALFWAY for day, _ in later)
    assert result["items"] == 1
    assert result["items_skipped"] == 1
    assert result["products"] == 1
    assert result["stores"] == 1
    assert result["predictions"] == 3
    assert result["mape_percent"]["last_seen"] == pytest.approx(
        100 * (9 / 110 + 5 / 115 + 3 / 112) / 3, abs=1e-3
    )
    assert result["mape_percent"]["model"] == pytest.approx(100 * sum(model_errors) / 3, abs=1e-3)
    assert result["range_80_coverage"] == pytest.approx(inside / 3, abs=1e-3)


# Shelf prices per pack at each dunnhumby store: eggs 12 ct, milk 1 gal.
STORE_PRICES = {"1": {"eggs": 300, "milk": 400}, "2": {"eggs": 360, "milk": 300}}
STORE_PRICES["3"] = {"eggs": 330, "milk": 330}
SIZES = {"eggs": (12.0, "ct"), "milk": (1.0, "gal")}


def household_trips(con, household: int, trips: list[tuple[int, str]]) -> None:
    """One basket per trip with a pack of eggs and of milk: (days since START, store)."""
    for day, store in trips:
        basket = con.execute(
            """INSERT INTO receipts (person_id, chain, branch, bought_on, total_cents)
               VALUES ($household, 'dunnhumby', $store, $day, 700) RETURNING id""",
            {"household": household, "store": store, "day": START + timedelta(days=day)},
        ).fetchone()[0]
        for item_id, cents in STORE_PRICES[store].items():
            amount, unit = SIZES[item_id]
            con.execute(
                """INSERT INTO purchases
                   VALUES ($basket, $item_id, 'p', 1, $amount, $unit, $cents, false)""",
                {
                    "basket": basket,
                    "item_id": item_id,
                    "amount": amount,
                    "unit": unit,
                    "cents": cents,
                },
            )


def alternating(gaps: list[int], stores: str) -> list[tuple[int, str]]:
    days = [sum(gaps[:n]) for n in range(len(gaps) + 1)]
    return [(day, stores[n % len(stores)]) for n, day in enumerate(days)]


def test_the_pipeline_check_plans_each_household_with_ten_baskets_at_the_busiest_stores():
    con = connect(":memory:")
    household_trips(con, 1, alternating([6, 8, 7, 7, 6, 8, 7, 7, 6, 8, 7], "12"))
    household_trips(con, 2, alternating([7, 7, 8, 6, 7, 7, 8, 6, 7, 7, 8], "21"))
    # 9 baskets at stores 1 and 2 and 2 at store 3, so household 3 isn't tried.
    household_trips(con, 3, alternating([5, 9, 7, 8, 6, 7, 9, 6, 7, 8], "12121212133"))

    # Two minutes per stop values, so the two busiest stores, 1 and 2. Time is free.
    result = backtest_plan(con, load_catalog(), [10, 20], 0, "sunday")

    # Each household needs a pack of each. Store 2 alone: 360 + 300 = 660. Eggs at store 1 and
    # milk at store 2: 300 + 300 = 600, which is 60 / 660 = 9.091% less.
    assert result == {
        "label": "pipeline check on dunnhumby households, not a savings claim",
        "stores": 2,
        "households_tried": 2,
        "households_with_a_plan": 2,
        "households_with_nothing_due": 0,
        "households_with_an_unpriced_item": 0,
        "items_planned": 4,
        "solver_failures": 0,
        "difference_from_single_store_percent": {"mean": -9.091, "median": -9.091},
    }


def truth_line(name: str, quantity: int, price_cents: int, product: str) -> dict:
    return {
        "printed_name": name,
        "quantity": quantity,
        "size": "",
        "price_cents": price_cents,
        "on_sale": False,
        "product": product,
    }


def model_answer(lines: list[tuple[str, int, int]], total_cents: int) -> str:
    return json.dumps(
        {
            "chain": "Market Basket",
            "branch": "400 Somerville Ave",
            "bought_on": "2026-08-24",
            "lines": [
                {"name": name, "quantity": quantity, "price_cents": cents}
                for name, quantity, cents in lines
            ],
            "total_cents": total_cents,
        }
    )


def test_reading_is_scored_line_by_line_on_every_receipt_read_and_staples_on_the_saved_ones(
    tmp_path,
):
    truth = [
        {
            "file": "a.png",
            "card_last4": "4417",
            "lines": [
                truth_line("EGGS LG 12CT", 1, 299, "large eggs, 12 count"),
                truth_line("WHOLE MILK GAL", 1, 369, "whole milk, 1 gallon"),
                truth_line("WHT BREAD", 2, 500, "whole wheat bread"),
            ],
        },
        {
            "file": "b.png",
            "card_last4": "1234",
            "lines": [
                truth_line("BANANAS", 1, 113, "bananas, by the pound"),
                truth_line("LEMONS", 1, 99, "lemons, each"),
            ],
        },
        {"file": "c.png", "card_last4": "5555", "lines": [truth_line("TOFU", 1, 249, "tofu")]},
    ]
    product_ids = {
        "large eggs, 12 count": "eggs",
        "whole milk, 1 gallon": "milk",
        "whole wheat bread": "wheat_bread",
        "bananas, by the pound": "bananas",
        "lemons, each": "lemons",
        "tofu": "tofu",
    }
    (tmp_path / "truth.json").write_text(json.dumps(truth))
    (tmp_path / "product_ids.json").write_text(json.dumps(product_ids))
    answers = {
        # Adds up, so it is saved. The card's last digits slipped in as an item.
        "a": model_answer(
            [
                ("EGGS LG 12CT", 1, 299),
                ("WHOLE MILK", 1, 369),
                ("WHT BREAD", 2, 500),
                ("REF 4417", 1, 0),
            ],
            1168,
        ),
        # Lemons read wrong, so the total fails, but the bananas still count.
        "b": model_answer([("BANANAS", 1, 113), ("LEMONS", 1, 89)], 212),
        "c": "not json",
    }
    staples = {"EGGS LG 12CT": "eggs", "WHOLE MILK": "other", "WHT BREAD": "wheat_bread"}

    def ask_model(prompt: str, schema: dict) -> str:
        if "item_id" in schema["properties"]:
            name = prompt.rsplit("\n", 1)[1]
            return json.dumps({"item_id": staples.get(name, "other")})
        return answers[prompt.rsplit("Receipt:\n", 1)[1]]

    result = backtest_reading(tmp_path, load_catalog(), lambda image: image.stem, ask_model)

    assert result == {
        "label": "synthetic receipts made without knowledge of the parser, not real receipts",
        "receipts": 3,
        "receipts_read": 2,
        "receipts_saved": 1,
        "truth_lines": 5,
        "read_lines": 6,
        "correct_lines": 4,
        "total_checks_share": 0.333,
        "line_precision": 0.667,
        "line_recall": 0.8,
        "saved_lines_scored_for_staple": 3,
        "right_staple_share": 0.667,
        "redaction_violations": 1,
    }


def test_a_saved_receipt_paid_in_cash_has_no_card_digits_to_look_for(tmp_path):
    truth = [{"file": "a.png", "card_last4": None, "lines": [truth_line("TOFU", 1, 249, "tofu")]}]
    (tmp_path / "truth.json").write_text(json.dumps(truth))
    (tmp_path / "product_ids.json").write_text(json.dumps({"tofu": "tofu"}))

    def ask_model(prompt: str, schema: dict) -> str:
        if "item_id" in schema["properties"]:
            return json.dumps({"item_id": "tofu"})
        return model_answer([("TOFU", 1, 249)], 249)

    result = backtest_reading(tmp_path, load_catalog(), lambda image: image.stem, ask_model)

    assert result["receipts_saved"] == 1
    assert result["redaction_violations"] == 0


def friend_trips(con, name: str, trips: list[tuple[int, str]], thighs: bool = False) -> None:
    """A friend's receipts, each with eggs and milk, and boneless thighs with no size if asked.

    No size means no unit price, and thighs have no BLS series, so no store has a price for them.
    """
    person = con.execute(
        "INSERT INTO people (name) VALUES ($name) RETURNING id", {"name": name}
    ).fetchone()[0]
    household_trips(con, person, trips)
    if not thighs:
        return
    for (receipt_id,) in con.execute(
        "SELECT id FROM receipts WHERE person_id = $person", {"person": person}
    ).fetchall():
        con.execute(
            """INSERT INTO purchases
               VALUES ($id, 'chicken_thighs', 'THIGHS', 1, NULL, NULL, 800, false)""",
            {"id": receipt_id},
        )


def test_savings_plans_the_day_after_each_receipt_from_the_tenth_on_for_people_with_ten():
    public = connect(":memory:")
    household_trips(public, 1, alternating([6, 8, 7, 7, 6, 8, 7, 7, 6, 8, 7], "12"))
    household_trips(public, 2, alternating([7, 7, 8, 6, 7, 7, 8, 6, 7, 7, 8], "21"))
    con = connect(":memory:")
    # 11 receipts, so the 10th and the 11th are planned.
    friend_trips(con, "ana", alternating([7, 7, 7, 7, 7, 7, 7, 7, 7, 7], "12"))
    # 9 receipts: too few.
    friend_trips(con, "ben", alternating([7, 6, 8, 7, 7, 6, 8, 7], "21"), thighs=True)
    # 10 receipts, but nobody has a price for the thighs, so the plan leaves them out.
    friend_trips(con, "cal", alternating([6, 8, 7, 7, 6, 8, 7, 7, 7], "12"), thighs=True)
    people = [Person(name, "sunday", (), 0) for name in ("ana", "ben", "cal")]
    stores = [Store("dunnhumby", "1", 10), Store("dunnhumby", "2", 20)]

    result = backtest_savings(con, public, load_catalog(), people, stores)

    # As in the pipeline check: a pack of each, store 2 alone 660, the plan 600, 9.091% less.
    assert result == {
        "label": "synthetic receipts, not real baskets",
        "people": 2,
        "people_under_10_receipts": 1,
        "stores": 2,
        "baskets": 3,
        "baskets_with_a_plan": 3,
        "baskets_with_nothing_due": 0,
        "baskets_with_an_unpriced_item": 1,
        "items_left_out_unpriced": 1,
        "solver_failures": 0,
        "items_planned": 6,
        "percent_cheaper_than_single_store": {"mean": 9.091, "median": 9.091},
        "percent_cheaper_on_groceries_alone": {"mean": 9.091, "median": 9.091},
    }


def test_the_plan_is_compared_with_one_store_counting_time_and_on_groceries_alone():
    day = date(2026, 12, 6)
    run_out = RunOut(median=day, low=day, high=day)
    needs = [Need("eggs", 1, 12.0, run_out), Need("milk", 2, 2.0, run_out)]
    far, near_1, near_2 = Store("x", "far", 60), Store("x", "near 1", 10), Store("x", "near 2", 10)
    # Cents per egg and per gallon at each store.
    cents = {far: (25, 200), near_1: (30, 800), near_2: (100, 260)}
    prices = {
        (item, (store.chain, store.branch)): Price(price, price, price, "seen here", day)
        for store, pair in cents.items()
        for item, price in zip(["eggs", "milk"], pair, strict=True)
    }
    # At $12 an hour a stop costs 1200 at the far store and 200 at a near one.
    person = Person("ana", "sunday", (), 1200)

    with_time, groceries_alone = percent_above_single_store(
        needs, prices, [far, near_1, near_2], person
    )

    # One store: the far one, 300 + 400 groceries and 1200 of time, 1900. The plan: eggs at
    # near 1 and milk at near 2, 360 + 520 groceries and 400 of time, 1280. Counting time the
    # plan is 32.6% cheaper, but its groceries alone cost 880 against 700, 25.7% more.
    assert with_time == pytest.approx(100 * (1280 - 1900) / 1900)
    assert groceries_alone == pytest.approx(100 * (880 - 700) / 700)
