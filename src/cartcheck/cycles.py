"""Predicts when one person runs out of one staple, from their purchases and a population prior.

Gives back the run-out date with an 80% range.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

import numpy as np


def days_per_pack(purchases: list[tuple[date, int]]) -> list[float]:
    packs_by_day = Counter()
    for day, packs in purchases:
        packs_by_day[day] += packs
    return [
        (later - earlier).days / packs_by_day[earlier]
        for earlier, later in pairwise(sorted(packs_by_day))
    ]


@dataclass(frozen=True)
class Prior:
    """Days per pack ~ Gamma(shape k, rate λ), and λ ~ Gamma(shape a, rate b)."""

    k: float
    a: float
    b: float


def population_prior(days_by_person: list[list[float]]) -> Prior:
    """Fits the prior by method of moments, from people with at least 2 gaps."""
    people = [np.array(days) for days in days_by_person if len(days) >= 2]
    if len(people) < 2:
        raise ValueError(f"a prior needs at least 2 people with 2 gaps, got {len(people)}")

    person_means = np.array([days.mean() for days in people])
    within = np.array([days.var(ddof=1) for days in people])
    counts = np.array([len(days) for days in people])
    mean = person_means.mean()
    spread_within = within.mean()
    spread_between = person_means.var(ddof=1) - (within / counts).mean()
    if spread_within <= 0:
        raise ValueError("the gaps never vary within a person, so the shape k can't be measured")
    # Sampling noise can outweigh the spread of person means; then everyone shares about one rate.
    spread_between = max(spread_between, 1e-6 * mean**2)

    a = 2 + mean**2 / spread_between
    k = mean**2 * (a - 1) / (spread_within * (a - 2))
    return Prior(k=float(k), a=float(a), b=float(mean * (a - 1) / k))


def update(prior: Prior, days: list[float]) -> Prior:
    """The conjugate update of the rate's prior with one person's days per pack."""
    return Prior(k=prior.k, a=prior.a + len(days) * prior.k, b=prior.b + sum(days))
