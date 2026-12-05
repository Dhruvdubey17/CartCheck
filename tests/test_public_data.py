import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from cartcheck.catalog import load_catalog
from cartcheck.db import connect
from cartcheck.public_data import load_bls, load_dunnhumby

PUBLIC = Path(__file__).parent / "fixtures" / "public"


def loaded():
    transactions = pd.read_csv(
        PUBLIC / "transactions.csv",
        dtype={"household_id": str, "store_id": str, "basket_id": str, "product_id": str},
        parse_dates=["transaction_timestamp"],
    )
    products = pd.read_csv(PUBLIC / "products.csv", dtype=str)
    con = connect(":memory:")
    load_dunnhumby(transactions, products, load_catalog(), con)
    return con


def test_the_shelf_price_is_the_sales_value_plus_the_retailer_discount():
    rows = (
        loaded()
        .execute(
            """SELECT r.bought_on, p.price_cents, p.on_sale FROM purchases p
           JOIN receipts r ON r.id = p.receipt_id WHERE p.item_id = 'eggs' ORDER BY r.bought_on"""
        )
        .fetchall()
    )
    assert rows == [(date(2017, 1, 1), 299, False), (date(2017, 1, 8), 299, True)]


def test_purchases_keep_quantity_and_the_package_size_in_the_catalog_unit():
    row = (
        loaded()
        .execute(
            """SELECT quantity, size_amount, size_unit, price_cents
           FROM purchases WHERE item_id = 'milk'"""
        )
        .fetchall()
    )
    assert row == [(2, 1.0, "gal", 500)]


def test_products_outside_the_catalog_and_zero_quantity_rows_are_left_out():
    con = loaded()
    assert con.execute("SELECT count(*) FROM purchases").fetchone() == (3,)


def test_households_become_people_and_baskets_become_receipts_at_their_store():
    con = loaded()
    assert con.execute("SELECT count(*) FROM people").fetchone() == (2,)
    receipt = con.execute(
        "SELECT chain, branch, bought_on, total_cents FROM receipts WHERE id = 31198655051"
    ).fetchone()
    assert receipt == ("dunnhumby", "406", date(2017, 1, 1), 850)


def test_data_missing_a_column_is_rejected():
    products = pd.read_csv(PUBLIC / "products.csv", dtype=str).drop(columns=["package_size"])
    with pytest.raises(ValueError, match="package_size"):
        load_dunnhumby(pd.DataFrame(), products, load_catalog(), connect(":memory:"))


def test_bls_monthly_prices_load_in_cents_and_skip_annual_and_missing_values():
    con = connect(":memory:")
    load_bls(json.loads((PUBLIC / "bls_response.json").read_text()), con)
    rows = con.execute("SELECT series, month, price_cents FROM bls_prices ORDER BY ALL").fetchall()
    assert rows == [
        ("APU0000708111", date(2026, 9, 1), 242),
        ("APU0000708111", date(2026, 10, 1), 232),
        ("APU0000711311", date(2026, 9, 1), 172),
    ]


def test_a_failed_bls_request_is_reported():
    with pytest.raises(ValueError, match="daily threshold"):
        load_bls(
            {"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold reached"]},
            connect(":memory:"),
        )
