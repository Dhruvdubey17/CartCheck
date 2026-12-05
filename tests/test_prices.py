from datetime import date, timedelta

import pytest

from cartcheck.prices import Level, Noise, kalman_step, run_filter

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
