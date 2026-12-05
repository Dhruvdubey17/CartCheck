"""Runs CartCheck from the command line: add, needs, have, plan, fetch and backtest.

Takes the arguments, prints the result, and returns the exit code: 0 done, 1 nothing to buy this
week, 2 an error.
"""

import argparse
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from cartcheck import read
from cartcheck.needs import WEEKDAYS
from cartcheck.plan import Store, Subscription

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


def main(
    argv: list[str] | None = None,
    read_text: Callable[[Path], str] = read.read_text,
    ask_model: Callable[[str, dict], str] = read.ask_local_model,
) -> int:
    parser = argparse.ArgumentParser(prog="cartcheck", description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default="data", help="where the databases and config live")
    commands = parser.add_subparsers(dest="command", required=True)
    needs = commands.add_parser("needs", help="this week's list, with run-out dates and ranges")
    needs.add_argument("person")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    try:
        config_path = data_dir / "config.toml"
        config = load_config(config_path)
        if args.person not in config.people:
            raise ValueError(
                f"{args.person} isn't in {config_path}. Add a [[people]] entry for them."
            )
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    return 0
