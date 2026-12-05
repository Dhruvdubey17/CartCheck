from datetime import date, timedelta

import pytest

from cartcheck.backtest import backtest_cycles
from cartcheck.cycles import population_prior, predict_run_out
from cartcheck.db import connect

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
