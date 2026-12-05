"""Opens the DuckDB file, creates the tables, and saves checked receipts into them."""

from pathlib import Path

import duckdb

from cartcheck.receipt import Receipt
from cartcheck.units import parse_size

SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS people_ids;
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY DEFAULT nextval('people_ids'),
    name VARCHAR NOT NULL UNIQUE
);
CREATE SEQUENCE IF NOT EXISTS receipt_ids;
CREATE TABLE IF NOT EXISTS receipts (
    id BIGINT PRIMARY KEY DEFAULT nextval('receipt_ids'),  -- dunnhumby basket ids need 64 bits
    person_id INTEGER NOT NULL,
    chain VARCHAR NOT NULL,
    branch VARCHAR NOT NULL,
    bought_on DATE NOT NULL,
    total_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS purchases (
    receipt_id BIGINT NOT NULL,
    item_id VARCHAR NOT NULL,
    raw_name VARCHAR NOT NULL,
    quantity INTEGER NOT NULL,
    size_amount DOUBLE,
    size_unit VARCHAR,
    price_cents INTEGER NOT NULL,
    on_sale BOOLEAN NOT NULL
);
CREATE TABLE IF NOT EXISTS name_matches (
    chain VARCHAR NOT NULL,
    raw_name VARCHAR NOT NULL,
    item_id VARCHAR NOT NULL,
    PRIMARY KEY (chain, raw_name)
);
CREATE TABLE IF NOT EXISTS still_have (
    person_id INTEGER NOT NULL,
    item_id VARCHAR NOT NULL,
    checked_on DATE NOT NULL
);
CREATE TABLE IF NOT EXISTS bls_prices (
    series VARCHAR NOT NULL,
    month DATE NOT NULL,
    price_cents INTEGER NOT NULL
);
"""


def connect(path: str | Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(path))
    con.execute(SCHEMA)
    return con


def find_or_add_person(con: duckdb.DuckDBPyConnection, name: str) -> int:
    row = con.execute("SELECT id FROM people WHERE name = $name", {"name": name}).fetchone()
    if row:
        return row[0]
    return con.execute(
        "INSERT INTO people (name) VALUES ($name) RETURNING id", {"name": name}
    ).fetchone()[0]


def save_receipt(
    con: duckdb.DuckDBPyConnection, person: str, receipt: Receipt, item_ids: list[str]
) -> int:
    # One transaction, so a failure never leaves half a receipt behind.
    con.begin()
    try:
        receipt_id = con.execute(
            """INSERT INTO receipts (person_id, chain, branch, bought_on, total_cents)
               VALUES ($person_id, $chain, $branch, $bought_on, $total_cents) RETURNING id""",
            {
                "person_id": find_or_add_person(con, person),
                "chain": receipt.chain,
                "branch": receipt.branch,
                "bought_on": receipt.bought_on,
                "total_cents": receipt.total_cents,
            },
        ).fetchone()[0]
        for line, item_id in zip(receipt.lines, item_ids, strict=True):
            # Many receipts print the size inside the name, as in GV EGGS LG 12CT.
            size = parse_size(line.size or line.name)
            con.execute(
                """INSERT INTO purchases VALUES ($receipt_id, $item_id, $raw_name, $quantity,
                   $size_amount, $size_unit, $price_cents, $on_sale)""",
                {
                    "receipt_id": receipt_id,
                    "item_id": item_id,
                    "raw_name": line.name,
                    "quantity": line.quantity,
                    "size_amount": size.amount if size else None,
                    "size_unit": size.unit if size else None,
                    "price_cents": line.price_cents,
                    "on_sale": line.on_sale,
                },
            )
    except Exception:
        con.rollback()
        raise
    con.commit()
    return receipt_id
