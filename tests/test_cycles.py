from datetime import date

import numpy as np
import pytest

from cartcheck.cycles import Prior, days_per_pack, population_prior, update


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
