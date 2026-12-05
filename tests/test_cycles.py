from datetime import date, timedelta

import numpy as np
import pytest
from scipy.stats import betaprime

from cartcheck.cycles import (
    Prior,
    RunOut,
    days_per_pack,
    fit_priors,
    population_prior,
    predict_run_out,
    purchase_days,
    update,
)
from cartcheck.db import connect, save_receipt
from cartcheck.receipt import LineItem, Receipt

PRIOR = Prior(k=2.0, a=5.0, b=20.0)


def test_days_per_pack_divides_each_gap_by_the_packs_bought_at_its_start():
    purchases = [(date(2017, 1, 1), 2), (date(2017, 1, 11), 1), (date(2017, 1, 15), 1)]
    assert days_per_pack(purchases) == [5.0, 4.0]


def test_purchases_on_the_same_day_are_merged_and_order_does_not_matter():
    purchases = [(date(2017, 1, 13), 1), (date(2017, 1, 1), 1), (date(2017, 1, 1), 2)]
    assert days_per_pack(purchases) == [4.0]


def test_the_prior_is_recovered_from_a_population_with_known_numbers():
    k, a, b = 3.0, 6.0, 10.0
    rng = np.random.default_rng(0)
    rates = rng.gamma(a, 1 / b, size=2000)
    population = [list(rng.gamma(k, 1 / rate, size=8)) for rate in rates]

    prior = population_prior(population)

    assert prior.k * prior.b / (prior.a - 1) == pytest.approx(k * b / (a - 1), rel=0.03)
    assert prior.k == pytest.approx(k, rel=0.1)
    assert prior.a == pytest.approx(a, rel=0.25)


def test_people_with_fewer_than_two_gaps_are_left_out_of_the_prior():
    with pytest.raises(ValueError, match="2 people"):
        population_prior([[4.0, 6.0], [7.0], []])


def test_a_population_whose_person_averages_agree_still_gets_a_prior():
    prior = population_prior([[4.0, 6.0], [6.0, 4.0]])
    assert prior.k * prior.b / (prior.a - 1) == pytest.approx(5.0)


def test_a_population_whose_gaps_never_vary_has_no_prior():
    with pytest.raises(ValueError, match="never vary"):
        population_prior([[5.0, 5.0], [7.0, 7.0]])


def test_the_update_adds_n_times_k_to_a_and_the_days_to_b():
    # 3 gaps of shape 2 add 6 to a; 3 + 5 + 4 days add 12 to b.
    assert update(Prior(k=2.0, a=5.0, b=20.0), [3.0, 5.0, 4.0]) == Prior(k=2.0, a=11.0, b=32.0)


def test_the_run_out_date_and_range_match_scipy():
    # Gaps of 5 and 6 days give a = 5 + 2 * 2 and b = 20 + 11. The last trip bought 2 packs.
    purchases = [(date(2017, 1, 1), 1), (date(2017, 1, 6), 1), (date(2017, 1, 12), 2)]
    lasts = betaprime(2.0, 9.0, scale=31.0 * 2)
    expected = [date(2017, 1, 12) + timedelta(days=round(lasts.ppf(q))) for q in (0.5, 0.1, 0.9)]

    assert predict_run_out(purchases, PRIOR) == RunOut(*expected)


def test_still_having_some_pushes_the_date_later_and_never_earlier():
    purchases = [(date(2017, 1, 1), 1), (date(2017, 1, 6), 1), (date(2017, 1, 12), 2)]
    before = predict_run_out(purchases, PRIOR)
    for days_later in (0, 3, 10, 30, 90):
        after = predict_run_out(purchases, PRIOR, date(2017, 1, 12) + timedelta(days=days_later))
        assert after.low >= before.low
        assert after.median >= before.median
        assert after.high >= before.high
    assert after.median > before.median


def test_a_person_with_one_purchase_gets_the_population_answer():
    lasts = betaprime(PRIOR.k, PRIOR.a, scale=PRIOR.b)
    expected = [date(2017, 3, 1) + timedelta(days=round(lasts.ppf(q))) for q in (0.5, 0.1, 0.9)]

    assert predict_run_out([(date(2017, 3, 1), 1)], PRIOR) == RunOut(*expected)


def test_purchase_days_sums_each_persons_packs_per_item_and_day_and_skips_other():
    con = connect(":memory:")
    lines = [
        LineItem(name="EGGS 12CT", price_cents=300),
        LineItem(name="EGGS 18CT", quantity=2, price_cents=800),
        LineItem(name="PAPER TOWELS", price_cents=899),
    ]
    for day in (1, 8):
        receipt = Receipt(
            chain="Target",
            branch="Fenway",
            bought_on=date(2026, 11, day),
            lines=lines,
            total_cents=1999,
        )
        save_receipt(con, "alex", receipt, ["eggs", "eggs", "other"])

    assert purchase_days(con) == {"eggs": {1: [(date(2026, 11, 1), 3), (date(2026, 11, 8), 3)]}}


def test_priors_are_fit_per_item_and_an_item_that_cannot_be_fit_is_left_out():
    priors = fit_priors({"eggs": [[4.0, 6.0], [6.0, 4.0]], "coffee": [[7.0], [5.0, 9.0]]})
    assert priors == {"eggs": population_prior([[4.0, 6.0], [6.0, 4.0]])}
