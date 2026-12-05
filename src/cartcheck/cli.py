"""Runs CartCheck from the command line: add, needs, have, plan, fetch and backtest.

Takes the arguments, prints the result, and returns the exit code: 0 done, 1 nothing to buy this
week, 2 an error.
"""

import argparse
import difflib
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb

from cartcheck import read
from cartcheck.catalog import CatalogItem, load_catalog
from cartcheck.db import connect, find_or_add_person, save_receipt
from cartcheck.match import match_items
from cartcheck.needs import WEEKDAYS
from cartcheck.plan import Store, Subscription
from cartcheck.read import parse_receipt
from cartcheck.receipt import dollars

# What each config field must be, as the error message puts it.
KINDS = {
    str: "text",
    int: "a whole number, 0 or more",
    list: "a list",
    date: "a date like 2026-12-05",
}


@dataclass(frozen=True)
class Person:
    name: str
    shop_day: str  # a lowercase weekday name
    subscriptions: tuple[Subscription, ...]
    cents_per_hour: int


@dataclass(frozen=True)
class Config:
    people: dict[str, Person]
    stores: dict[Store, str]  # each store and the address text printed on its receipts


def field(entry: dict, key: str, kind: type, where: str):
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

    people = {}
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
    return Config(people=people, stores=stores)


def add(
    con: duckdb.DuckDBPyConnection,
    person: str,
    images: list[Path],
    stores: dict[Store, str],
    read_text: Callable[[Path], str],
    ask_model: Callable[[str, dict], str],
) -> int:
    """Reads each receipt, saves the ones that add up, and prints what was read."""
    catalog = load_catalog()
    failed = False
    for image in images:
        if not image.is_file():
            print(f"{image}: not saved, there's no file there.")
            failed = True
            continue
        try:
            receipt = parse_receipt(read_text(image), ask_model)
        except ValueError as error:
            print(f"{image}: not saved, {error}")
            failed = True
            continue

        # The model reads the branch as the address printed on the receipt.
        known = [s for s, address in stores.items() if address.lower() in receipt.branch.lower()]
        if known:
            receipt = receipt.model_copy(
                update={"chain": known[0].chain, "branch": known[0].branch}
            )
        names = [line.name for line in receipt.lines]
        item_ids = match_items(names, receipt.chain, catalog, ask_model, con)
        save_receipt(con, person, receipt, item_ids)

        print(
            f"{image}: {receipt.chain} ({receipt.branch}), {receipt.bought_on}, "
            f"{dollars(receipt.total_cents)}, saved"
        )
        if not known:
            print("  No store in the config has this receipt's address, so it was saved as read.")
        width = max(len(name) for name in names)
        for line, item_id in zip(receipt.lines, item_ids, strict=True):
            print(f"  {line.name:<{width}}  {dollars(line.price_cents):>7}  {item_id}")
    return 2 if failed else 0


def have(
    con: duckdb.DuckDBPyConnection,
    person: str,
    item_id: str,
    on: date,
    catalog: dict[str, CatalogItem],
) -> int:
    """Saves that the person still had some of the item on that day."""
    if item_id not in catalog:
        closest = difflib.get_close_matches(item_id, catalog, n=3)
        hint = f" The closest: {', '.join(closest)}." if closest else ""
        raise ValueError(f"{item_id} isn't a catalog id.{hint}")
    con.execute(
        "INSERT INTO still_have VALUES ($person_id, $item_id, $on)",
        {"person_id": find_or_add_person(con, person), "item_id": item_id, "on": on},
    )
    print(f"Noted: {person} still had some {catalog[item_id].name} on {on}.")
    return 0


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
    for command in (needs, have_command):
        command.add_argument("--on", type=date.fromisoformat, default=date.today(), help="a date")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    try:
        config_path = data_dir / "config.toml"
        config = load_config(config_path)
        if args.person not in config.people:
            raise ValueError(
                f"{args.person} isn't in {config_path}. Add a [[people]] entry for them."
            )
        con = connect(data_dir / "cartcheck.duckdb")
        if args.command == "add":
            return add(con, args.person, args.images, config.stores, read_text, ask_model)
        if args.command == "have":
            return have(con, args.person, args.item, args.on, load_catalog())
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    return 0
