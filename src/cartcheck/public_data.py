"""Downloads the public data (dunnhumby purchases, BLS prices) and loads it into CartCheck's tables.

dunnhumby households become people, its baskets become receipts, and its stores become branches
of one chain called "dunnhumby". Only products the catalog maps to a staple are kept.
"""

import json
import urllib.request
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pandas as pd
import pyreadr

from cartcheck.catalog import CatalogItem
from cartcheck.db import connect
from cartcheck.units import parse_size

TRANSACTIONS_URL = (
    "https://github.com/bradleyboehmke/completejourney/blob/master/data/transactions.rds?raw=true"
)
PRODUCTS_URL = (
    "https://github.com/bradleyboehmke/completejourney/blob/master/data/products.rda?raw=true"
)
BLS_URL = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
BLS_SERIES_PER_REQUEST = 25  # the v1 API's limit

TRANSACTION_COLUMNS = {
    "household_id",
    "store_id",
    "basket_id",
    "product_id",
    "quantity",
    "sales_value",
    "retail_disc",
    "transaction_timestamp",
}
PRODUCT_COLUMNS = {"product_id", "product_category", "product_type", "package_size"}

# In the completejourney data every discount is a positive number: what the shopper paid is
# sales_value, and the shelf price before the loyalty-card discount is sales_value + retail_disc.
LOAD_DUNNHUMBY = """
INSERT INTO people (id, name)
SELECT DISTINCT CAST(household_id AS INTEGER), 'household ' || household_id FROM transactions;

INSERT INTO receipts (id, person_id, chain, branch, bought_on, total_cents)
SELECT CAST(basket_id AS BIGINT),
       CAST(any_value(household_id) AS INTEGER),
       'dunnhumby',
       any_value(store_id),
       CAST(min(transaction_timestamp) AS DATE),
       CAST(round(sum(sales_value) * 100) AS INTEGER)
FROM transactions
GROUP BY basket_id;

INSERT INTO purchases
SELECT CAST(t.basket_id AS BIGINT),
       s.item_id,
       t.product_id,
       CAST(t.quantity AS INTEGER),
       p.size_amount,
       p.size_unit,
       CAST(round((t.sales_value + t.retail_disc) * 100) AS INTEGER),
       t.retail_disc > 0
FROM transactions t
JOIN sized_products p USING (product_id)
JOIN staples s USING (product_category, product_type)
WHERE t.quantity >= 1;
"""


def load_dunnhumby(
    transactions: pd.DataFrame,
    products: pd.DataFrame,
    catalog: dict[str, CatalogItem],
    con: duckdb.DuckDBPyConnection,
) -> None:
    missing = (TRANSACTION_COLUMNS - set(transactions.columns)) | (
        PRODUCT_COLUMNS - set(products.columns)
    )
    if missing:
        raise ValueError(f"the dunnhumby data is missing columns: {sorted(missing)}")

    sizes = [parse_size(text) if isinstance(text, str) else None for text in products.package_size]
    sized_products = products.assign(
        size_amount=[size.amount if size else None for size in sizes],
        size_unit=[size.unit if size else None for size in sizes],
    )
    staples = pd.DataFrame(
        [
            (category, kind, item.id)
            for item in catalog.values()
            for category, kind in item.dunnhumby
        ],
        columns=["product_category", "product_type", "item_id"],
    )
    con.register("transactions", transactions)
    con.register("sized_products", sized_products)
    con.register("staples", staples)
    con.execute(LOAD_DUNNHUMBY)


def load_bls(response: dict, con: duckdb.DuckDBPyConnection) -> None:
    if response.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError(f"the BLS request failed: {response.get('message')}")
    for series in response["Results"]["series"]:
        for row in series["data"]:
            # M13 is the annual average, and "-" marks a month with no price collected.
            if row["period"] == "M13" or row["value"] == "-":
                continue
            con.execute(
                "INSERT INTO bls_prices VALUES ($series, $month, $price_cents)",
                {
                    "series": series["seriesID"],
                    "month": date(int(row["year"]), int(row["period"][1:]), 1),
                    "price_cents": round(Decimal(row["value"]) * 100),
                },
            )


def fetch(data_dir: Path, catalog: dict[str, CatalogItem]) -> None:
    """Downloads everything into data_dir/public/ and rebuilds data_dir/public.duckdb."""
    public_dir = data_dir / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(TRANSACTIONS_URL, public_dir / "transactions.rds")
    urllib.request.urlretrieve(PRODUCTS_URL, public_dir / "products.rda")
    transactions = next(iter(pyreadr.read_r(public_dir / "transactions.rds").values()))
    products = next(iter(pyreadr.read_r(public_dir / "products.rda").values()))

    database = data_dir / "public.duckdb"
    database.unlink(missing_ok=True)
    con = connect(database)
    load_dunnhumby(transactions, products, catalog, con)

    series = sorted({item.bls_series for item in catalog.values() if item.bls_series})
    for start in range(0, len(series), BLS_SERIES_PER_REQUEST):
        request = urllib.request.Request(
            BLS_URL,
            data=json.dumps({"seriesid": series[start : start + BLS_SERIES_PER_REQUEST]}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=60) as reply:
            load_bls(json.load(reply), con)
    con.close()
