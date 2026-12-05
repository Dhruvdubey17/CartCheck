from datetime import date

from cartcheck.cycles import days_per_pack


def test_days_per_pack_divides_each_gap_by_the_packs_bought_at_its_start():
    purchases = [(date(2017, 1, 1), 2), (date(2017, 1, 11), 1), (date(2017, 1, 15), 1)]
    assert days_per_pack(purchases) == [5.0, 4.0]


def test_purchases_on_the_same_day_are_merged_and_order_does_not_matter():
    purchases = [(date(2017, 1, 13), 1), (date(2017, 1, 1), 1), (date(2017, 1, 1), 2)]
    assert days_per_pack(purchases) == [4.0]
