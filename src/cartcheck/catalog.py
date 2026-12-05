"""Loads catalog.toml: the staples CartCheck tracks, keyed by id."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

CATALOG_PATH = Path(__file__).parent / "catalog.toml"


@dataclass(frozen=True)
class CatalogItem:
    id: str
    name: str
    unit: str  # ct, lb or gal: what prices are per
    shelf_life_days: int
    bls_series: str = ""
    bls_size: str = ""  # the amount one BLS average price buys, e.g. "12 CT"
    dunnhumby: tuple[tuple[str, str], ...] = ()  # (product_category, product_type) pairs


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, CatalogItem]:
    catalog = {}
    for entry in tomllib.loads(path.read_text())["items"]:
        if entry["id"] in catalog:
            raise ValueError(f"catalog id {entry['id']} appears twice")
        pairs = tuple(tuple(pair) for pair in entry.pop("dunnhumby", []))
        catalog[entry["id"]] = CatalogItem(**entry, dunnhumby=pairs)
    return catalog
