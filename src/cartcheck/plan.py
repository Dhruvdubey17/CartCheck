"""Plans where to buy this week's list, as an integer program over the nearby stores.

Gives back the stores to use, the items at each with their price estimates, the total with its
range, and the cheapest single store for comparison.
"""

from dataclasses import dataclass
from datetime import date

import pulp

from cartcheck.needs import Need
from cartcheck.prices import Price

# (item id, (chain, branch)) -> that item's price estimate at that store, per catalog unit
type Prices = dict[tuple[str, tuple[str, str]], Price]


@dataclass(frozen=True)
class Store:
    chain: str
    branch: str
    minutes_per_stop: int


@dataclass(frozen=True)
class Subscription:
    name: str
    chains: tuple[str, ...]  # the chains it delivers from
    delivery_fee_cents: int
    free_delivery_minimum_cents: int  # 0 means the fee is never waived
    markup_percent: int


@dataclass(frozen=True)
class Person:
    name: str
    shop_day: str  # a lowercase weekday name
    subscriptions: tuple[Subscription, ...]
    cents_per_hour: int


@dataclass(frozen=True)
class Line:
    item_id: str
    cents: int  # for the whole amount needed
    low_cents: int
    high_cents: int
    source: str
    last_seen: date | None


@dataclass(frozen=True)
class Order:
    chain: str
    branch: str
    delivered_by: str  # the subscription's name, or "" when bought in person
    lines: tuple[Line, ...]
    fee_cents: int  # the delivery fee, 0 when waived or in person


@dataclass(frozen=True)
class Plan:
    orders: tuple[Order, ...]
    total_cents: int  # items plus delivery fees
    low_cents: int
    high_cents: int
    time_cents: int  # what the stops' minutes are worth at the person's cents per hour


@dataclass(frozen=True)
class WeekPlan:
    by_stops: tuple[Plan | None, ...]  # the cheapest plan with at most 1, 2, ... max_stops stops
    single_store: Plan | None  # the cheapest one store for the whole list, in person


def priced_line(need: Need, price: Price, markup_percent: int) -> Line:
    units = need.amount * (100 + markup_percent) / 100
    return Line(
        item_id=need.item_id,
        cents=round(price.cents * units),
        low_cents=round(price.low_cents * units),
        high_cents=round(price.high_cents * units),
        source=price.source,
        last_seen=price.last_seen,
    )


def chosen(lines: dict[tuple[str, Store], Line], bought: dict, store: Store) -> tuple[Line, ...]:
    """The lines the solver picked at this store."""
    return tuple(lines[i, s] for (i, s), var in bought.items() if s == store and var.value() > 0.5)


def cheapest_plan(
    needs: list[Need],
    prices: Prices,
    stores: list[Store],
    subscriptions: list[Subscription],
    cents_per_hour: int,
    max_stops: int,
) -> Plan | None:
    """The cheapest way to buy every need with at most max_stops stops. None if there is none.

    subscriptions are the ones this person has.
    """
    # shortcut: a chain two of the person's subscriptions cover goes through the first one
    # listed. Choose per order if that ever happens.
    delivers = {}
    for store in stores:
        covering = [sub for sub in subscriptions if store.chain in sub.chains]
        if covering:
            delivers[store] = covering[0]

    # What buying item i at store s costs, in person and delivered, for each pair with a price.
    shelf, delivered = {}, {}
    for need in needs:
        for store in stores:
            price = prices.get((need.item_id, (store.chain, store.branch)))
            if price is None:
                continue
            shelf[need.item_id, store] = priced_line(need, price, 0)
            if store in delivers:
                markup = delivers[store].markup_percent
                delivered[need.item_id, store] = priced_line(need, price, markup)
    unpriced = [need.item_id for need in needs if not any(i == need.item_id for i, _ in shelf)]
    if unpriced:
        raise ValueError(
            f"No store has a price yet for {', '.join(unpriced)}. "
            "Add a receipt from a nearby store that has it."
        )

    problem = pulp.LpProblem("weekly_shop", pulp.LpMinimize)
    # Numbered names, because chain names can hold characters the solver's files don't allow.
    in_person = {
        key: problem.add_variable(f"in_person_{n}", cat="Binary") for n, key in enumerate(shelf)
    }
    by_delivery = {
        key: problem.add_variable(f"by_delivery_{n}", cat="Binary")
        for n, key in enumerate(delivered)
    }
    visit = {
        store: problem.add_variable(f"visit_{n}", cat="Binary") for n, store in enumerate(stores)
    }
    deliver = {
        store: problem.add_variable(f"deliver_{n}", cat="Binary")
        for n, store in enumerate(delivers)
    }
    waived = {
        store: problem.add_variable(f"waived_{n}", cat="Binary") for n, store in enumerate(delivers)
    }

    stop_cents = {store: store.minutes_per_stop * cents_per_hour / 60 for store in stores}
    problem += (
        pulp.lpSum(shelf[key].cents * bought for key, bought in in_person.items())
        + pulp.lpSum(delivered[key].cents * bought for key, bought in by_delivery.items())
        + pulp.lpSum(stop_cents[store] * visit[store] for store in stores)
        + pulp.lpSum(
            sub.delivery_fee_cents * (deliver[s] - waived[s]) for s, sub in delivers.items()
        )
    )

    for need in needs:
        problem += (
            pulp.lpSum(var for (i, _), var in in_person.items() if i == need.item_id)
            + pulp.lpSum(var for (i, _), var in by_delivery.items() if i == need.item_id)
            == 1
        )
    for (_, store), bought in in_person.items():
        problem += bought <= visit[store]
    for (_, store), bought in by_delivery.items():
        problem += bought <= deliver[store]
    for store, subscription in delivers.items():
        problem += visit[store] + deliver[store] <= 1
        problem += waived[store] <= deliver[store]
        order_cents = pulp.lpSum(
            delivered[i, s].cents * var for (i, s), var in by_delivery.items() if s == store
        )
        problem += order_cents >= subscription.free_delivery_minimum_cents * waived[store]
        if subscription.free_delivery_minimum_cents == 0:
            problem += waived[store] == 0
    problem += pulp.lpSum(visit.values()) + pulp.lpSum(deliver.values()) <= max_stops

    stats = problem.solve(pulp.COIN_CMD(msg=False))
    if stats.status != pulp.LpSolveStatus.Optimal:
        return None

    orders = []
    time_cents = 0.0
    for store in stores:
        lines = chosen(shelf, in_person, store)
        if lines:
            orders.append(Order(store.chain, store.branch, "", lines, fee_cents=0))
            time_cents += stop_cents[store]
        lines = chosen(delivered, by_delivery, store)
        if lines:
            fee = 0 if waived[store].value() > 0.5 else delivers[store].delivery_fee_cents
            orders.append(Order(store.chain, store.branch, delivers[store].name, lines, fee))
    every_line = [line for order in orders for line in order.lines]
    fees = sum(order.fee_cents for order in orders)
    return Plan(
        orders=tuple(orders),
        total_cents=sum(line.cents for line in every_line) + fees,
        low_cents=sum(line.low_cents for line in every_line) + fees,
        high_cents=sum(line.high_cents for line in every_line) + fees,
        time_cents=round(time_cents),
    )


def plan_week(
    needs: list[Need],
    prices: Prices,
    stores: list[Store],
    subscriptions: list[Subscription],
    cents_per_hour: int,
    max_stops: int,
) -> WeekPlan:
    """Solves again for each number of stops, so the output can say what one more stop saves."""
    return WeekPlan(
        by_stops=tuple(
            cheapest_plan(needs, prices, stores, subscriptions, cents_per_hour, stops)
            for stops in range(1, max_stops + 1)
        ),
        # Same estimates and value of time, one store, no delivery.
        single_store=cheapest_plan(needs, prices, stores, [], cents_per_hour, 1),
    )
