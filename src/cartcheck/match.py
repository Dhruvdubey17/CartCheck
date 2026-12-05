"""Matches receipt line names to catalog ids with the local model, caching each answer per chain."""

import json
from collections.abc import Callable

import duckdb

from cartcheck.catalog import CatalogItem

PROMPT = """Which grocery staple is this receipt line? Answer with one id from the list below, or
"other" if it is none of them.

{choices}

Receipt line:
{name}"""


def match_items(
    names: list[str],
    chain: str,
    catalog: dict[str, CatalogItem],
    ask_model: Callable[[str, dict], str],
    con: duckdb.DuckDBPyConnection,
) -> list[str]:
    choices = "\n".join(f"{item.id}: {item.name}" for item in catalog.values())
    schema = {
        "type": "object",
        "properties": {"item_id": {"type": "string", "enum": [*catalog, "other"]}},
        "required": ["item_id"],
    }
    item_ids = []
    for name in names:
        cached = con.execute(
            "SELECT item_id FROM name_matches WHERE chain = $chain AND raw_name = $name",
            {"chain": chain, "name": name},
        ).fetchone()
        if cached:
            item_ids.append(cached[0])
            continue

        answer = ask_model(PROMPT.format(choices=choices, name=name), schema)
        try:
            item_id = json.loads(answer)["item_id"]
        except json.JSONDecodeError, KeyError, TypeError:
            item_id = "other"
        if item_id not in catalog:
            item_id = "other"

        con.execute(
            "INSERT INTO name_matches VALUES ($chain, $name, $item_id)",
            {"chain": chain, "name": name, "item_id": item_id},
        )
        item_ids.append(item_id)
    return item_ids
