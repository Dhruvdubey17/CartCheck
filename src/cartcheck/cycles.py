"""Predicts when one person runs out of one staple, from their purchases and a population prior.

Gives back the run-out date with an 80% range.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise

import duckdb
import numpy as np
from scipy.stats import betaprime

PURCHASE_DAYS = """
SELECT p.item_id, r.person_id, r.bought_on, sum(p.quantity)
FROM purchases p JOIN receipts r ON r.id = p.receipt_id
WHERE p.item_id != 'other'
GROUP BY ALL
ORDER BY ALL
"""


def purchase_days(con: duckdb.DuckDBPyConnection) -> dict[str, dict[int, list[tuple[date, int]]]]:
    """item -> person id -> [(day, packs bought that day)], sorted by day."""
    by_item = {}
    for item_id, person_id, day, packs in con.execute(PURCHASE_DAYS).fetchall():
        by_item.setdefault(item_id, {}).setdefault(person_id, []).append((day, int(packs)))
    return by_item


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


def fit_priors(days_by_item: dict[str, list[list[float]]]) -> dict[str, Prior]:
    """A prior for each item whose population allows one. The others are left out."""
    priors = {}
    for item_id, days_by_person in days_by_item.items():
        try:
            priors[item_id] = population_prior(days_by_person)
        except ValueError:
            continue
    return priors


def update(prior: Prior, days: list[float]) -> Prior:
    """The conjugate update of the rate's prior with one person's days per pack."""
    return Prior(k=prior.k, a=prior.a + len(days) * prior.k, b=prior.b + sum(days))


@dataclass(frozen=True)
class RunOut:
    median: date
    low: date  # 10th percentile
    high: date  # 90th percentile


def predict_run_out(
    purchases: list[tuple[date, int]], prior: Prior, still_have_on: date | None = None
) -> RunOut:
    """Predicts when the packs bought on the last purchase day run out."""
    posterior = update(prior, days_per_pack(purchases))
    last_day = max(day for day, _ in purchases)
    packs = sum(packs for day, packs in purchases if day == last_day)
    lasts = betaprime(posterior.k, posterior.a, scale=posterior.b * packs)
    # Having some left on day t rules out lasting less than t. isf on the tail stays accurate.
    left = lasts.sf((still_have_on - last_day).days) if still_have_on else 1.0
    low, median, high = (
        last_day + timedelta(days=round(lasts.isf((1 - q) * left))) for q in (0.1, 0.5, 0.9)
    )
    return RunOut(median=median, low=low, high=high)
