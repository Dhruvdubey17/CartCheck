import math
from datetime import date, timedelta

import numpy as np
import pytest

from cartcheck.catalog import load_catalog
from cartcheck.db import connect, save_receipt
from cartcheck.prices import (
    Level,
    Noise,
    fit_noise,
    kalman_step,
    load_bls_cents,
    load_sightings,
    price_today,
    run_filter,
)
from cartcheck.receipt import LineItem, Receipt

DAY = date(2026, 9, 1)
NOISE = Noise(q=1e-4, r=4e-3)
BACK_BAY = ("Trader Joe's", "Back Bay")
CAMBRIDGE = ("Trader Joe's", "Cambridge")
SEAPORT = ("Trader Joe's", "Seaport")
FENWAY = ("Star Market", "Fenway")


def test_a_kalman_step_grows_the_variance_over_the_gap_then_moves_halfway_to_the_sighting():
    # Variance 0.01 + 10 days * 0.001 = 0.02, so the gain is 0.02 / (0.02 + 0.02) = 0.5.
    before = Level(mean=0.0, variance=0.01, last_seen=DAY)
    after = kalman_step(before, DAY + timedelta(days=10), 0.1, Noise(q=0.001, r=0.02))
    assert after.mean == pytest.approx(0.05)
    assert after.variance == pytest.approx(0.01)
    assert after.last_seen == DAY + timedelta(days=10)


def test_the_filter_starts_at_the_first_sighting_with_variance_r_then_steps():
    noise = Noise(q=0.001, r=0.02)
    sightings = [(DAY, 1.0), (DAY + timedelta(days=20), 1.4)]
    # Variance 0.02 + 20 * 0.001 = 0.04, gain 0.04 / 0.06 = 2/3.
    assert run_filter(sightings[:1], noise) == Level(mean=1.0, variance=0.02, last_seen=DAY)
    level = run_filter(sightings, noise)
    assert level.mean == pytest.approx(1.0 + 0.4 * 2 / 3)
    assert level.variance == pytest.approx(0.04 / 3)


def test_q_and_r_are_recovered_from_simulated_branches_with_known_noise():
    q, r = 1e-4, 4e-3
    rng = np.random.default_rng(0)
    histories = []
    for _ in range(150):
        day, level, sightings = DAY, 5.0, []
        for gap in rng.integers(1, 30, size=30):
            day += timedelta(days=int(gap))
            level += rng.normal(0, np.sqrt(q * gap))
            sightings.append((day, level + rng.normal(0, np.sqrt(r))))
        histories.append(sightings)

    noise = fit_noise(histories)

    assert noise.q == pytest.approx(q, rel=0.3)
    assert noise.r == pytest.approx(r, rel=0.15)


def test_noise_is_not_fit_from_fewer_than_ten_repeat_sightings():
    histories = [[(DAY, 1.0), (DAY + timedelta(days=7), 1.1)]] * 9 + [[(DAY, 1.0)]]
    with pytest.raises(ValueError, match="got 9"):
        fit_noise(histories)


def test_an_item_seen_at_the_store_is_priced_from_its_level_with_an_80_percent_range():
    sightings = {"eggs": {BACK_BAY: [(DAY, math.log(30))]}}
    today = DAY + timedelta(days=10)

    price = price_today("eggs", BACK_BAY, today, sightings, NOISE, {})

    half_width = 1.2816 * math.sqrt(4e-3 + 10 * 1e-4 + 4e-3)
    assert price.cents == 30
    assert price.low_cents == round(30 * math.exp(-half_width))
    assert price.high_cents == round(30 * math.exp(half_width))
    assert price.source == "seen here"
    assert price.last_seen == DAY


def test_the_range_widens_with_the_days_since_the_last_sighting():
    sightings = {"eggs": {BACK_BAY: [(DAY, math.log(30)), (DAY + timedelta(days=7), math.log(32))]}}
    fresh = price_today("eggs", BACK_BAY, DAY + timedelta(days=8), sightings, NOISE, {})
    stale = price_today("eggs", BACK_BAY, DAY + timedelta(days=90), sightings, NOISE, {})
    assert stale.cents == fresh.cents
    assert stale.low_cents < fresh.low_cents
    assert stale.high_cents > fresh.high_cents


def test_a_sale_price_does_not_move_the_level():
    con = connect(":memory:")
    lines = [
        (DAY, LineItem(name="EGGS LG 12CT", price_cents=360)),
        (DAY, LineItem(name="MILK 1 GAL", price_cents=400)),
        (DAY, LineItem(name="GUM", price_cents=150)),
        (DAY + timedelta(days=7), LineItem(name="EGGS LG 12CT", price_cents=180, on_sale=True)),
    ]
    for (day, line), item_id in zip(lines, ["eggs", "milk", "other", "eggs"], strict=True):
        receipt = Receipt(
            chain="Market Basket",
            branch="Somerville",
            bought_on=day,
            lines=[line],
            total_cents=line.price_cents,
        )
        save_receipt(con, "dhruv", receipt, [item_id])

    sightings = load_sightings(con, load_catalog())

    store = ("Market Basket", "Somerville")
    assert sightings == {
        "eggs": {store: [(DAY, pytest.approx(math.log(30)))]},
        "milk": {store: [(DAY, pytest.approx(math.log(400)))]},
    }
    assert price_today("eggs", store, DAY + timedelta(days=8), sightings, NOISE, {}).cents == 30


def test_an_item_never_seen_at_the_branch_is_priced_from_the_chains_other_branches_pooled():
    later = DAY + timedelta(days=14)
    sightings = {
        "eggs": {
            BACK_BAY: [(DAY, math.log(30))],
            SEAPORT: [(later, math.log(33))],
            ("Star Market", "Fenway"): [(DAY, math.log(45))],
        }
    }

    price = price_today("eggs", CAMBRIDGE, later + timedelta(days=1), sightings, NOISE, {})

    level = run_filter([(DAY, math.log(30)), (later, math.log(33))], NOISE)
    assert price.cents == round(math.exp(level.mean))
    assert price.source == "seen at another Trader Joe's"
    assert price.last_seen == later


# Fenway runs 1.2, 1.2 and 1.0 times Back Bay on the items both have, so its index is 1.2.
TWO_STORES = {
    "milk": {BACK_BAY: [(DAY, math.log(300))], FENWAY: [(DAY, math.log(360))]},
    "bread": {BACK_BAY: [(DAY, math.log(200))], FENWAY: [(DAY, math.log(240))]},
    "butter": {BACK_BAY: [(DAY, math.log(400))], FENWAY: [(DAY, math.log(400))]},
    "eggs": {BACK_BAY: [(DAY, math.log(30))]},
}


def test_an_item_the_chain_never_had_is_priced_from_the_store_index_times_the_all_store_average():
    price = price_today("eggs", FENWAY, DAY, TWO_STORES, NOISE, {"eggs": 25})

    assert price.cents == 36  # 1.2 * 30
    assert price.low_cents == round(30 * 1.2**0.2)  # the 10th percentile of the three ratios
    assert price.high_cents == 36
    assert price.source == "store index times the all-store average"
    assert price.last_seen is None


def test_a_store_with_no_sightings_at_all_has_no_price():
    sightings = {"eggs": {BACK_BAY: [(DAY, math.log(30))]}}
    assert price_today("eggs", FENWAY, DAY, sightings, NOISE, {}) is None


def test_an_item_no_store_has_sold_is_priced_from_the_store_index_times_the_bls_average():
    price = price_today("rice", FENWAY, DAY, TWO_STORES, NOISE, {"rice": 100})

    assert price.cents == 120  # 1.2 * 100
    assert price.low_cents == round(100 * 1.2**0.2)
    assert price.high_cents == 120
    assert price.source == "store index times the BLS U.S. average"
    assert price.last_seen is None


def test_an_item_no_store_has_sold_and_without_a_bls_price_has_no_price():
    assert price_today("rice", FENWAY, DAY, TWO_STORES, NOISE, {}) is None


def test_the_bls_price_is_the_latest_month_in_cents_per_catalog_unit():
    con = connect(":memory:")
    for series, month, cents in [
        ("APU0000708111", date(2026, 9, 1), 348),
        ("APU0000708111", date(2026, 10, 1), 360),  # eggs: 12 CT, so 30 cents an egg
        ("APU0000709112", date(2026, 10, 1), 410),  # milk: 1 GAL
    ]:
        con.execute("INSERT INTO bls_prices VALUES (?, ?, ?)", [series, month, cents])

    assert load_bls_cents(con, load_catalog()) == {"eggs": 30, "milk": 410}
