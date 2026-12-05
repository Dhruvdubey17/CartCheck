from datetime import date, timedelta

import numpy as np
import pytest

from cartcheck.prices import Level, Noise, fit_noise, kalman_step, run_filter

DAY = date(2026, 9, 1)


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
