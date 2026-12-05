from datetime import date

from cartcheck.needs import next_shop_day

SATURDAY = date(2026, 12, 5)
SUNDAY = date(2026, 12, 6)


def test_the_next_shop_day_is_the_first_day_on_or_after_today_with_the_shop_weekday():
    assert next_shop_day(SATURDAY, "sunday") == SUNDAY
    assert next_shop_day(SUNDAY, "sunday") == SUNDAY
    assert next_shop_day(SUNDAY, "saturday") == date(2026, 12, 12)
