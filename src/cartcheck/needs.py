"""Turns one person's run-out predictions into this week's list.

Gives back each needed item with how many packs to buy, the amount in catalog units, and the
prediction it came from.
"""

from datetime import date, timedelta

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def next_shop_day(today: date, shop_day: str) -> date:
    return today + timedelta(days=(WEEKDAYS.index(shop_day) - today.weekday()) % 7)
