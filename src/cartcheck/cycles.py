"""Predicts when one person runs out of one staple, from their purchases and a population prior.

Gives back the run-out date with an 80% range.
"""

from collections import Counter
from datetime import date
from itertools import pairwise


def days_per_pack(purchases: list[tuple[date, int]]) -> list[float]:
    packs_by_day = Counter()
    for day, packs in purchases:
        packs_by_day[day] += packs
    return [
        (later - earlier).days / packs_by_day[earlier]
        for earlier, later in pairwise(sorted(packs_by_day))
    ]
