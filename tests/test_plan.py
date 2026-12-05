from datetime import date

import pytest

from cartcheck.cycles import RunOut
from cartcheck.needs import Need
from cartcheck.plan import Store, Subscription, cheapest_plan, plan_week
from cartcheck.prices import Price

DAY = date(2026, 11, 20)
RUN_OUT = RunOut(median=DAY, low=DAY, high=DAY)
EGGS = Need("eggs", packs=1, amount=12.0, run_out=RUN_OUT)  # 12 ct
MILK = Need("milk", packs=2, amount=2.0, run_out=RUN_OUT)  # 2 gal
MARKET_BASKET = Store("Market Basket", "Somerville", minutes_per_stop=30)
STAR_MARKET = Store("Star Market", "Fenway", minutes_per_stop=30)
FAR_MARKET_BASKET = Store("Market Basket", "Somerville", minutes_per_stop=60)  # $12 at $12/h
INSTACART = Subscription(
    "Instacart+",
    chains=("Market Basket",),
    delivery_fee_cents=500,
    free_delivery_minimum_cents=1000,
    markup_percent=0,
)


def priced(store: Store, **cents_per_unit: int) -> dict[tuple[str, tuple[str, str]], Price]:
    """Prices seen at this store on DAY, each with a range of 1 cent either side."""
    return {
        (item, (store.chain, store.branch)): Price(cents, cents - 1, cents + 1, "seen here", DAY)
        for item, cents in cents_per_unit.items()
    }


def test_one_store_cheapest_for_everything_gets_the_whole_list():
    prices = priced(MARKET_BASKET, eggs=25, milk=200) | priced(STAR_MARKET, eggs=30, milk=210)
    plan = cheapest_plan([EGGS, MILK], prices, [MARKET_BASKET, STAR_MARKET], [], 1200, 2)

    [order] = plan.orders
    assert (order.chain, order.branch) == ("Market Basket", "Somerville")
    # Each line costs the price per unit times the amount needed: 12 x 25 and 2 x 200.
    assert [(line.item_id, line.cents) for line in order.lines] == [("eggs", 300), ("milk", 400)]
    assert (order.lines[0].source, order.lines[0].last_seen) == ("seen here", DAY)
    assert (plan.total_cents, plan.low_cents, plan.high_cents) == (700, 686, 714)


def test_a_cheap_item_is_not_worth_an_extra_stop():
    # Star Market's milk saves 10 cents, but a 30-minute stop at $12 an hour costs 600.
    prices = priced(MARKET_BASKET, eggs=25, milk=200) | priced(STAR_MARKET, eggs=30, milk=195)
    stores = [MARKET_BASKET, STAR_MARKET]

    plan = cheapest_plan([EGGS, MILK], prices, stores, [], 1200, 2)
    assert [order.chain for order in plan.orders] == ["Market Basket"]
    assert (plan.total_cents, plan.time_cents) == (700, 600)

    time_is_free = cheapest_plan([EGGS, MILK], prices, stores, [], 0, 2)
    assert [order.chain for order in time_is_free.orders] == ["Market Basket", "Star Market"]
    assert time_is_free.total_cents == 690


def test_max_stops_caps_how_many_stores_the_plan_uses():
    prices = priced(MARKET_BASKET, eggs=25, milk=200) | priced(STAR_MARKET, eggs=30, milk=195)
    plan = cheapest_plan([EGGS, MILK], prices, [MARKET_BASKET, STAR_MARKET], [], 0, 1)
    assert [order.chain for order in plan.orders] == ["Market Basket"]


def test_there_is_no_plan_when_no_allowed_set_of_stores_has_every_item():
    prices = priced(MARKET_BASKET, eggs=25) | priced(STAR_MARKET, milk=200)
    assert cheapest_plan([EGGS, MILK], prices, [MARKET_BASKET, STAR_MARKET], [], 0, 1) is None


def test_a_delivery_fee_is_waived_only_when_the_order_clears_the_minimum():
    prices = priced(FAR_MARKET_BASKET, eggs=25, milk=400)

    # $3 of eggs: delivered for 300 + 500 beats a stop worth 1200.
    small = cheapest_plan([EGGS], prices, [FAR_MARKET_BASKET], [INSTACART], 1200, 2)
    [order] = small.orders
    assert (order.delivered_by, order.fee_cents) == ("Instacart+", 500)
    assert (small.total_cents, small.low_cents, small.high_cents, small.time_cents) == (
        800,
        788,
        812,
        0,
    )

    # $11 clears the $10 minimum, so the fee is waived.
    large = cheapest_plan([EGGS, MILK], prices, [FAR_MARKET_BASKET], [INSTACART], 1200, 2)
    [order] = large.orders
    assert (order.delivered_by, order.fee_cents) == ("Instacart+", 0)
    assert large.total_cents == 1100


def test_a_free_delivery_minimum_of_zero_never_waives_the_fee():
    prime = Subscription(
        "Prime", ("Market Basket",), 500, free_delivery_minimum_cents=0, markup_percent=0
    )
    prices = priced(FAR_MARKET_BASKET, eggs=25, milk=400)
    plan = cheapest_plan([EGGS, MILK], prices, [FAR_MARKET_BASKET], [prime], 1200, 2)
    [order] = plan.orders
    assert (order.delivered_by, order.fee_cents) == ("Prime", 500)
    assert plan.total_cents == 1600


def test_a_person_without_a_subscription_never_gets_delivery():
    prices = priced(FAR_MARKET_BASKET, eggs=25)
    plan = cheapest_plan([EGGS], prices, [FAR_MARKET_BASKET], [], 1200, 2)
    [order] = plan.orders
    assert (order.delivered_by, order.fee_cents) == ("", 0)
    assert (plan.total_cents, plan.time_cents) == (300, 1200)


def test_a_subscription_delivers_only_from_the_chains_it_covers():
    target_only = Subscription("Target Circle 360", ("Target",), 0, 3500, 0)
    prices = priced(FAR_MARKET_BASKET, eggs=25)
    plan = cheapest_plan([EGGS], prices, [FAR_MARKET_BASKET], [target_only], 1200, 2)
    assert plan.orders[0].delivered_by == ""


def test_a_delivered_item_costs_the_markup_more_and_the_marked_up_order_meets_the_minimum():
    marked_up = Subscription("Instacart+", ("Market Basket",), 500, 1000, markup_percent=10)
    # On the shelf 300 + 650 = 950, under the minimum. Delivered 330 + 715 = 1045, over it.
    prices = priced(FAR_MARKET_BASKET, eggs=25, milk=325)
    plan = cheapest_plan([EGGS, MILK], prices, [FAR_MARKET_BASKET], [marked_up], 1200, 2)
    [order] = plan.orders
    assert [(line.item_id, line.cents) for line in order.lines] == [("eggs", 330), ("milk", 715)]
    assert (order.lines[0].low_cents, order.lines[0].high_cents) == (317, 343)
    assert (order.fee_cents, plan.total_cents) == (0, 1045)


def test_an_item_no_store_has_a_price_for_is_an_error_that_names_it():
    with pytest.raises(ValueError, match="No store has a price yet for milk. Add a receipt"):
        cheapest_plan([EGGS, MILK], priced(MARKET_BASKET, eggs=25), [MARKET_BASKET], [], 0, 2)


# Star Market is the cheapest single store (750 against 800), but eggs are cheaper at Market Basket.
SPLIT_PRICES = priced(MARKET_BASKET, eggs=25, milk=250) | priced(STAR_MARKET, eggs=30, milk=195)


def test_max_stops_of_one_matches_the_single_store_comparison():
    week = plan_week([EGGS, MILK], SPLIT_PRICES, [MARKET_BASKET, STAR_MARKET], [], 0, 1)
    assert week.by_stops == (week.single_store,)
    assert [order.chain for order in week.single_store.orders] == ["Star Market"]
    assert week.single_store.total_cents == 750


def test_the_week_is_solved_again_for_each_number_of_stops_up_to_the_cap():
    week = plan_week([EGGS, MILK], SPLIT_PRICES, [MARKET_BASKET, STAR_MARKET], [], 0, 2)
    assert [plan.total_cents for plan in week.by_stops] == [750, 690]


def test_the_single_store_comparison_is_in_person_even_for_a_subscriber():
    prices = priced(FAR_MARKET_BASKET, eggs=25)
    week = plan_week([EGGS], prices, [FAR_MARKET_BASKET], [INSTACART], 1200, 1)
    assert week.by_stops[0].orders[0].delivered_by == "Instacart+"
    assert week.single_store.orders[0].delivered_by == ""
