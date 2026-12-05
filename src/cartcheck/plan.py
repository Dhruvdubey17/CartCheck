"""Plans where to buy this week's list, as an integer program over the nearby stores.

Gives back the stores to use, the items at each with their price estimates, and the total.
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
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Plan:
    orders: tuple[Order, ...]
    total_cents: int
    low_cents: int
    high_cents: int
    time_cents: int  # what the stops' minutes are worth at the person's cents per hour


def priced_line(need: Need, price: Price) -> Line:
    return Line(
        item_id=need.item_id,
        cents=round(price.cents * need.amount),
        low_cents=round(price.low_cents * need.amount),
        high_cents=round(price.high_cents * need.amount),
        source=price.source,
        last_seen=price.last_seen,
    )


def cheapest_plan(
    needs: list[Need],
    prices: Prices,
    stores: list[Store],
    subscriptions: list,
    cents_per_hour: int,
    max_stops: int,
) -> Plan | None:
    """The cheapest way to buy every need with at most max_stops stops. None if there is none."""
    # The line for buying item i at store s, for each pair that has a price.
    shelf = {}
    for need in needs:
        for store in stores:
            price = prices.get((need.item_id, (store.chain, store.branch)))
            if price is not None:
                shelf[need.item_id, store] = priced_line(need, price)

    problem = pulp.LpProblem("weekly_shop", pulp.LpMinimize)
    # Numbered names, because chain names can hold characters the solver's files don't allow.
    in_person = {
        key: problem.add_variable(f"in_person_{n}", cat="Binary") for n, key in enumerate(shelf)
    }
    visit = {
        store: problem.add_variable(f"visit_{n}", cat="Binary") for n, store in enumerate(stores)
    }

    stop_cents = {store: store.minutes_per_stop * cents_per_hour / 60 for store in stores}
    problem += pulp.lpSum(shelf[key].cents * in_person[key] for key in in_person) + pulp.lpSum(
        stop_cents[store] * visit[store] for store in stores
    )

    for need in needs:
        problem += pulp.lpSum(v for (i, _), v in in_person.items() if i == need.item_id) == 1
    for (_, store), bought in in_person.items():
        problem += bought <= visit[store]
    problem += pulp.lpSum(visit.values()) <= max_stops

    stats = problem.solve(pulp.COIN_CMD(msg=False))
    if stats.status != pulp.LpSolveStatus.Optimal:
        return None

    orders = []
    time_cents = 0.0
    for store in stores:
        lines = tuple(
            shelf[i, s]
            for (i, s), bought in in_person.items()
            if s == store and bought.value() > 0.5
        )
        if lines:
            orders.append(Order(store.chain, store.branch, lines))
            time_cents += stop_cents[store]
    every_line = [line for order in orders for line in order.lines]
    return Plan(
        orders=tuple(orders),
        total_cents=sum(line.cents for line in every_line),
        low_cents=sum(line.low_cents for line in every_line),
        high_cents=sum(line.high_cents for line in every_line),
        time_cents=round(time_cents),
    )
