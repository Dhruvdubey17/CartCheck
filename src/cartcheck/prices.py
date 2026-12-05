"""Estimates today's price of a staple at a store from everyone's regular-price sightings.

Gives back the price in cents with an 80% range, where it came from, and when it was last seen.
"""

from dataclasses import dataclass
from datetime import date

import numpy as np
from scipy.optimize import minimize

MIN_REPEAT_SIGHTINGS = 10  # two parameters need more than a handful of prediction errors


@dataclass(frozen=True)
class Noise:
    q: float  # how far the log price drifts per day (variance)
    r: float  # how far one sighting strays from the level (variance)


@dataclass(frozen=True)
class Level:
    mean: float  # log cents per catalog unit
    variance: float
    last_seen: date


def predictive_variance(level: Level, day: date, noise: Noise) -> float:
    """How far a sighting on this day may land from the level: drift since last seen, plus noise."""
    return level.variance + noise.q * (day - level.last_seen).days + noise.r


def kalman_step(level: Level, day: date, log_price: float, noise: Noise) -> Level:
    variance = level.variance + noise.q * (day - level.last_seen).days
    gain = variance / (variance + noise.r)
    return Level(
        mean=level.mean + gain * (log_price - level.mean),
        variance=variance * (1 - gain),
        last_seen=day,
    )


def run_filter(sightings: list[tuple[date, float]], noise: Noise) -> Level:
    """Runs the filter over sightings sorted by day, starting at the first one."""
    (first_day, first), *rest = sightings
    level = Level(mean=first, variance=noise.r, last_seen=first_day)
    for day, log_price in rest:
        level = kalman_step(level, day, log_price, noise)
    return level


def negative_log_likelihood(
    log_noise: np.ndarray, histories: list[list[tuple[date, float]]]
) -> float:
    """Scores each sighting after a branch's first against the level predicted just before it."""
    noise = Noise(*np.exp(log_noise))
    total = 0.0
    for (first_day, first), *rest in histories:
        level = Level(mean=first, variance=noise.r, last_seen=first_day)
        for day, log_price in rest:
            spread = predictive_variance(level, day, noise)
            total += 0.5 * (np.log(spread) + (log_price - level.mean) ** 2 / spread)
            level = kalman_step(level, day, log_price, noise)
    return total


def fit_noise(histories: list[list[tuple[date, float]]]) -> Noise:
    """Fits q and r for one item by maximum likelihood, pooled across its branches."""
    histories = [sightings for sightings in histories if sightings]
    repeats = sum(len(sightings) - 1 for sightings in histories)
    if repeats < MIN_REPEAT_SIGHTINGS:
        raise ValueError(
            f"fitting q and r needs {MIN_REPEAT_SIGHTINGS} repeat sightings, got {repeats}"
        )
    # Bounds keep a variance from running off to zero when the data can't tell it apart from zero.
    fit = minimize(
        negative_log_likelihood,
        x0=[np.log(1e-4), np.log(1e-2)],
        args=(histories,),
        method="L-BFGS-B",
        bounds=[(-30, 2), (-30, 2)],
    )
    return Noise(*(float(value) for value in np.exp(fit.x)))
