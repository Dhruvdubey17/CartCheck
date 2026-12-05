"""Estimates today's price of a staple at a store from everyone's regular-price sightings.

Gives back the price in cents with an 80% range, where it came from, and when it was last seen.
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Noise:
    q: float  # how far the log price drifts per day (variance)
    r: float  # how far one sighting strays from the level (variance)


@dataclass(frozen=True)
class Level:
    mean: float  # log cents per catalog unit
    variance: float
    last_seen: date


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
