"""Runs CartCheck from the command line: add, needs, have, plan, fetch, backtest, readme, serve.

Takes the arguments, prints the result, and returns the exit code: 0 done, 1 nothing to buy this
week, 2 an error.
"""

import argparse
import difflib
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb

from cartcheck import backtest, public_data, read
from cartcheck.catalog import CatalogItem, load_catalog
from cartcheck.cycles import days_per_pack, fit_priors, purchase_days
from cartcheck.db import connect, find_or_add_person, save_receipt
from cartcheck.match import match_items
from cartcheck.needs import WEEKDAYS, Need, needs_this_week, next_shop_day
from cartcheck.plan import Line, Person, Plan, Store, Subscription, WeekPlan, plan_week
from cartcheck.prices import (
    fit_noises,
    load_bls_cents,
    load_sightings,
    prices_at,
    sightings_through,
)
from cartcheck.read import parse_receipt
from cartcheck.receipt import Receipt, dollars

MIN_RECEIPTS = 10
# The backtests run from the repo root, with the example config's stops and person.
EXAMPLE_CONFIG = Path("config.example.toml")
RESULTS = Path("results")

# What each config field must be, as the error message puts it.
KINDS = {
    str: "text",
    int: "a whole number, 0 or more",
    list: "a list",
    date: "a date like 2026-12-05",
}


@dataclass(frozen=True)
class Config:
    people: dict[str, Person]
    stores: dict[Store, str]  # each store and the address text printed on its receipts
    keys: dict[str, str]  # person -> the key for their web link, for the people who have one


def field(entry: dict, key: str, kind: type, where: str) -> str | int | list | date:
    value = entry.get(key)
    # type() rather than isinstance(), so true isn't a number and a date-time isn't a date.
    if type(value) is not kind or (kind is int and value < 0):
        raise ValueError(f"In the config, {where} needs {key} as {KINDS[kind]}.")
    return value


def tables(raw: dict, key: str) -> list[dict]:
    entries = raw.get(key, [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError(f"In the config, {key} should be a list of [[{key}]] tables.")
    return entries


def load_config(path: Path) -> Config:
    """Reads the config and checks every field the commands use."""
    if not path.is_file():
        raise ValueError(
            f"There's no config at {path}. Copy config.example.toml to {path} and edit it."
        )
    try:
        raw = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path} isn't valid TOML: {error}.") from error

    subscriptions = {}
    for n, entry in enumerate(tables(raw, "subscriptions"), start=1):
        where = f"subscription {n}"
        chains = field(entry, "chains", list, where)
        if not all(isinstance(chain, str) for chain in chains):
            raise ValueError(f"In the config, {where} needs chains as a list of chain names.")
        field(entry, "source_url", str, where)
        field(entry, "checked_on", date, where)
        name = field(entry, "name", str, where)
        subscriptions[name] = Subscription(
            name=name,
            chains=tuple(chains),
            delivery_fee_cents=field(entry, "delivery_fee_cents", int, where),
            free_delivery_minimum_cents=field(entry, "free_delivery_minimum_cents", int, where),
            markup_percent=field(entry, "markup_percent", int, where),
        )

    stores = {}
    for n, entry in enumerate(tables(raw, "stores"), start=1):
        where = f"store {n}"
        store = Store(
            chain=field(entry, "chain", str, where),
            branch=field(entry, "branch", str, where),
            minutes_per_stop=field(entry, "minutes_per_stop", int, where),
        )
        address = field(entry, "address", str, where)
        # An empty address would match every receipt.
        if not address.strip():
            raise ValueError(f"In the config, {where} needs address as text from its receipts.")
        stores[store] = address
    if not stores:
        raise ValueError("The config needs at least one [[stores]] entry.")

    people, keys = {}, {}
    for n, entry in enumerate(tables(raw, "people"), start=1):
        where = f"person {n}"
        name = field(entry, "name", str, where)
        shop_day = field(entry, "shop_day", str, where).lower()
        if shop_day not in WEEKDAYS:
            raise ValueError(f"In the config, {where} needs shop_day as a weekday like sunday.")
        names = field(entry, "subscriptions", list, where)
        unknown = [
            str(sub) for sub in names if not isinstance(sub, str) or sub not in subscriptions
        ]
        if unknown:
            raise ValueError(
                f"In the config, {where} lists subscriptions with no [[subscriptions]] entry: "
                f"{', '.join(unknown)}."
            )
        people[name] = Person(
            name=name,
            shop_day=shop_day,
            subscriptions=tuple(subscriptions[sub] for sub in names),
            cents_per_hour=field(entry, "cents_per_hour", int, where),
        )
        # Only cartcheck serve needs a key, so the other commands run without one.
        if "key" in entry:
            keys[name] = field(entry, "key", str, where)
    return Config(people=people, stores=stores, keys=keys)


NO_STORE_NOTE = "No store in the config has this receipt's address, so it was saved as read."


def read_and_save(
    con: duckdb.DuckDBPyConnection,
    person: str,
    image: Path,
    stores: dict[Store, str],
    read_text: Callable[[Path], str],
    ask_model: Callable[[str, dict], str],
) -> tuple[Receipt, list[str], bool]:
    """Reads one receipt and saves it if it adds up. Raises ValueError, saying why, if it doesn't.

    Gives back the receipt as saved, each line's catalog id, and whether a config store matched.
    """
    receipt = parse_receipt(read_text(image), ask_model)
    # The model reads the branch as the address printed on the receipt.
    known = [s for s, address in stores.items() if address.lower() in receipt.branch.lower()]
    if known:
        receipt = receipt.model_copy(update={"chain": known[0].chain, "branch": known[0].branch})
    names = [line.name for line in receipt.lines]
    item_ids = match_items(names, receipt.chain, load_catalog(), ask_model, con)
    save_receipt(con, person, receipt, item_ids)
    return receipt, item_ids, bool(known)


def add(
    con: duckdb.DuckDBPyConnection,
    person: str,
    images: list[Path],
    stores: dict[Store, str],
    read_text: Callable[[Path], str],
    ask_model: Callable[[str, dict], str],
) -> int:
    """Reads each receipt, saves the ones that add up, and prints what was read."""
    failed = False
    for image in images:
        if not image.is_file():
            print(f"{image}: not saved, there's no file there.")
            failed = True
            continue
        try:
            receipt, item_ids, known = read_and_save(
                con, person, image, stores, read_text, ask_model
            )
        except ValueError as error:
            print(f"{image}: not saved, {error}")
            failed = True
            continue

        print(
            f"{image}: {receipt.chain} ({receipt.branch}), {receipt.bought_on}, "
            f"{dollars(receipt.total_cents)}, saved"
        )
        if not known:
            print(f"  {NO_STORE_NOTE}")
        width = max(len(line.name) for line in receipt.lines)
        for line, item_id in zip(receipt.lines, item_ids, strict=True):
            print(f"  {line.name:<{width}}  {dollars(line.price_cents):>7}  {item_id}")
    return 2 if failed else 0


def have(
    con: duckdb.DuckDBPyConnection,
    person: str,
    item_id: str,
    on: date,
    catalog: dict[str, CatalogItem],
) -> None:
    """Saves that the person still had some of the item on that day."""
    if item_id not in catalog:
        closest = difflib.get_close_matches(item_id, catalog, n=3)
        hint = f" The closest: {', '.join(closest)}." if closest else ""
        raise ValueError(f"{item_id} isn't a catalog id.{hint}")
    con.execute(
        "INSERT INTO still_have VALUES ($person_id, $item_id, $on)",
        {"person_id": find_or_add_person(con, person), "item_id": item_id, "on": on},
    )


def saved_receipts(con: duckdb.DuckDBPyConnection, name: str) -> tuple[int | None, int]:
    """The person's id (None before their first receipt) and how many receipts they have saved."""
    row = con.execute(
        """SELECT p.id, count(r.id) FROM people p LEFT JOIN receipts r ON r.person_id = p.id
           WHERE p.name = $name GROUP BY p.id""",
        {"name": name},
    ).fetchone()
    return (row[0], row[1]) if row else (None, 0)


def too_few_receipts(name: str, saved: int) -> str:
    return (
        f"CartCheck needs {MIN_RECEIPTS} receipts from {name} before it can predict anything, "
        f"and has {saved}. Add {MIN_RECEIPTS - saved} more with cartcheck add."
    )


def person_with_receipts(con: duckdb.DuckDBPyConnection, name: str) -> int:
    """The person's id, once they have saved enough receipts to predict from."""
    person_id, saved = saved_receipts(con, name)
    if saved < MIN_RECEIPTS:
        raise ValueError(too_few_receipts(name, saved))
    return person_id


def open_public(data_dir: Path) -> duckdb.DuckDBPyConnection:
    path = data_dir / "public.duckdb"
    if not path.is_file():
        raise ValueError(f"There's no public data at {path}. Run cartcheck fetch first.")
    return duckdb.connect(str(path), read_only=True)


def weekly_needs(
    con: duckdb.DuckDBPyConnection,
    public: duckdb.DuckDBPyConnection,
    person_id: int,
    today: date,
    next_shop: date,
    catalog: dict[str, CatalogItem],
) -> tuple[list[Need], int]:
    """This week's list, and how many of the person's items had no prior to predict from."""
    everyone = [purchase_days(public), purchase_days(con)]
    bought = {
        item_id: people[person_id]
        for item_id, people in everyone[1].items()
        if person_id in people and item_id in catalog
    }
    # Each prior learns from everyone's days per pack: dunnhumby households and people here.
    days_by_item = {}
    for item_id in bought:
        days_by_item[item_id] = [
            days_per_pack(purchases)
            for days in everyone
            for purchases in days.get(item_id, {}).values()
        ]
    priors = fit_priors(days_by_item)
    needs = needs_this_week(con, person_id, bought, priors, catalog, next_shop, today)
    return needs, len(bought) - len(priors)


def item_label(need: Need, catalog: dict[str, CatalogItem]) -> str:
    item = catalog[need.item_id]
    return f"{item.name}, {round(need.amount, 2):g} {item.unit}"


def print_needs(
    name: str, needs: list[Need], next_shop: date, catalog: dict[str, CatalogItem]
) -> None:
    if not needs:
        print(f"Nothing {name} buys runs out before {next_shop + timedelta(days=7)}.")
        return
    print(f"{name}'s list for the shop on {next_shop:%A} {next_shop}:")
    labels = [item_label(need, catalog) for need in needs]
    width = max(len(label) for label in labels)
    for label, need in zip(labels, needs, strict=True):
        run_out = need.run_out
        print(
            f"  {label:<{width}}  runs out about {run_out.median} "
            f"(80% range {run_out.low} to {run_out.high})"
        )


def plan_for(
    con: duckdb.DuckDBPyConnection,
    public: duckdb.DuckDBPyConnection,
    person: Person,
    needs: list[Need],
    stores: list[Store],
    today: date,
    max_stops: int,
    catalog: dict[str, CatalogItem],
) -> WeekPlan:
    """Prices each need at each store from everyone's receipts, then plans up to max_stops."""
    # q and r come from the public data, which has far more repeat sightings than receipts here.
    # shortcut: fits every item on each run, about 8 seconds on the full public data. Fit once in
    # cartcheck fetch and save the values if that wait gets in the way.
    noises = fit_noises(load_sightings(public, catalog), list(catalog))
    prices = prices_at(
        [need.item_id for need in needs],
        [(store.chain, store.branch) for store in stores],
        today,
        sightings_through(load_sightings(con, catalog), today),
        noises,
        load_bls_cents(public, catalog),
    )
    return plan_week(
        needs, prices, stores, list(person.subscriptions), person.cents_per_hour, max_stops
    )


def price_source(line: Line, today: date) -> str:
    """Where a price came from and how old it is, as in "seen 6 days ago here"."""
    if line.last_seen is None:
        return line.source
    days = (today - line.last_seen).days
    ago = "1 day ago" if days == 1 else f"{days} days ago"
    return f"seen {ago} {line.source.removeprefix('seen ')}"


def plan_at_cap(name: str, week: WeekPlan) -> tuple[Plan, int]:
    """The plan at the stop cap, and how much one more stop would save (0 or less: nothing).

    week was solved for up to one stop more than the cap.
    """
    *_, plan, one_more = week.by_stops
    max_stops = len(week.by_stops) - 1
    if plan is None:
        raise ValueError(
            f"With at most {max_stops} stops, no plan covers {name}'s whole list. "
            f"Try --max-stops {max_stops + 1}."
        )
    return plan, plan.total_cents - one_more.total_cents if one_more else 0


def print_plan(
    name: str,
    week: WeekPlan,
    needs: list[Need],
    next_shop: date,
    today: date,
    catalog: dict[str, CatalogItem],
) -> None:
    """Prints the plan at the cap and what one more stop would save."""
    plan, saving = plan_at_cap(name, week)
    max_stops = len(week.by_stops) - 1
    if saving > 0:
        hint = f"{max_stops + 1} stops would save {dollars(saving)} more; capped at {max_stops}"
    else:
        hint = "one more stop wouldn't save enough to be worth the trip"
    print(f"Plan for {name}, week of {next_shop} ({hint})")
    print()

    labels = {need.item_id: item_label(need, catalog) for need in needs}
    width = max(len(label) for label in labels.values())
    for order in plan.orders:
        how = f"delivered by {order.delivered_by}" if order.delivered_by else "in person"
        if order.fee_cents:
            how += f" with a {dollars(order.fee_cents)} fee"
        cents = sum(line.cents for line in order.lines) + order.fee_cents
        print(f"{order.chain} ({order.branch}), {how}, about {dollars(cents)}")
        for line in order.lines:
            print(
                f"  {labels[line.item_id]:<{width}}  {dollars(line.cents):>7}   "
                f"{price_source(line, today)}"
            )
    print()

    total = (
        f"Total about {dollars(plan.total_cents)} "
        f"(range {dollars(plan.low_cents)} to {dollars(plan.high_cents)})."
    )
    if week.single_store is None:
        print(f"{total} No single store has everything on the list.")
        return
    [order] = week.single_store.orders
    print(
        f"{total} Cheapest single store: {order.chain} ({order.branch}), "
        f"about {dollars(week.single_store.total_cents)}."
    )


def main(
    argv: list[str] | None = None,
    read_text: Callable[[Path], str] = read.read_text,
    ask_model: Callable[[str, dict], str] = read.ask_local_model,
) -> int:
    parser = argparse.ArgumentParser(prog="cartcheck", description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default="data", help="where the databases and config live")
    commands = parser.add_subparsers(dest="command", required=True)
    add_command = commands.add_parser("add", help="read receipts and save the ones that add up")
    add_command.add_argument("person")
    add_command.add_argument("images", nargs="+", type=Path)
    needs = commands.add_parser("needs", help="this week's list, with run-out dates and ranges")
    needs.add_argument("person")
    have_command = commands.add_parser("have", help='"still have some": pushes a run-out later')
    have_command.add_argument("person")
    have_command.add_argument("item", help="a catalog id, like eggs")
    plan = commands.add_parser("plan", help="what to buy where this week")
    plan.add_argument("person")
    plan.add_argument("--max-stops", type=int, default=2, help="stores visited or delivering")
    for command in (needs, have_command, plan):
        command.add_argument("--on", type=date.fromisoformat, default=date.today(), help="a date")
    commands.add_parser("fetch", help="download the public data into the data dir")
    backtest_command = commands.add_parser("backtest", help="run a backtest, write results/*.json")
    backtest_command.add_argument(
        "which",
        nargs="?",
        choices=["public", "reading", "savings"],
        default="public",
        help="public: the models on the public data; reading: the labeled images in receipts/; "
        "savings: plans on the saved receipts",
    )
    commands.add_parser("readme", help="rewrite the results in README.md from results/*.json")
    serve = commands.add_parser("serve", help="serve the web page to friends on this Wi-Fi")
    serve.add_argument("--host", default="0.0.0.0", help="0.0.0.0 answers on every network")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    try:
        if args.command == "serve":
            # Imported here because the web module builds on this one.
            from cartcheck import web

            web.serve(args.host, args.port, data_dir, read_text, ask_model)
            return 0
        if args.command == "readme":
            # Imported here because the readme module builds on this one.
            from cartcheck import readme

            readme.update_readme(Path("README.md"), RESULTS)
            print("Wrote the results in README.md from results/.")
            return 0
        if args.command == "fetch":
            public_data.fetch(data_dir, load_catalog())
            print(f"Saved the public data to {data_dir / 'public.duckdb'}.")
            return 0
        if args.command == "backtest" and args.which == "reading":
            # Not part of the default backtest: every image costs an OCR pass and model calls.
            reading = backtest.backtest_reading(
                data_dir / "receipts", load_catalog(), read_text, ask_model
            )
            backtest.write_result(RESULTS, "reading", reading)
            print("Wrote results/reading.json.")
            return 0
        if args.command == "backtest" and args.which == "savings":
            config = load_config(data_dir / "config.toml")
            savings = backtest.backtest_savings(
                connect(data_dir / "cartcheck.duckdb"),
                open_public(data_dir),
                load_catalog(),
                list(config.people.values()),
                list(config.stores),
            )
            backtest.write_result(RESULTS, "savings", savings)
            print("Wrote results/savings.json.")
            return 0
        if args.command == "backtest":
            example = load_config(EXAMPLE_CONFIG)
            person = next(iter(example.people.values()))
            minutes_per_stop = [store.minutes_per_stop for store in example.stores]
            backtest.write_results(
                open_public(data_dir),
                RESULTS,
                minutes_per_stop,
                person.cents_per_hour,
                person.shop_day,
            )
            print("Wrote results/cycles.json, results/prices.json and results/plan.json.")
            return 0
        config_path = data_dir / "config.toml"
        config = load_config(config_path)
        if args.person not in config.people:
            raise ValueError(
                f"{args.person} isn't in {config_path}. Add a [[people]] entry for them."
            )
        con = connect(data_dir / "cartcheck.duckdb")
        if args.command == "add":
            return add(con, args.person, args.images, config.stores, read_text, ask_model)
        catalog = load_catalog()
        if args.command == "have":
            have(con, args.person, args.item, args.on, catalog)
            print(f"Noted: {args.person} still had some {catalog[args.item].name} on {args.on}.")
            return 0

        if args.command == "plan" and args.max_stops < 1:
            raise ValueError("--max-stops needs to be 1 or more.")
        person = config.people[args.person]
        person_id = person_with_receipts(con, args.person)
        public = open_public(data_dir)
        next_shop = next_shop_day(args.on, person.shop_day)
        needs, left_out = weekly_needs(con, public, person_id, args.on, next_shop, catalog)
        if args.command == "needs" or not needs:
            print_needs(args.person, needs, next_shop, catalog)
        else:
            # One stop more than the cap, so the plan can say what that stop would save.
            stores = list(config.stores)
            week = plan_for(
                con, public, person, needs, stores, args.on, args.max_stops + 1, catalog
            )
            print_plan(args.person, week, needs, next_shop, args.on, catalog)
        if left_out:
            print(f"Items left out (too little purchase history to predict): {left_out}.")
        return 0 if needs else 1
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
