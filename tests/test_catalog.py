from pathlib import Path

import pytest

from cartcheck.catalog import load_catalog
from cartcheck.units import parse_size

FIXTURES = Path(__file__).parent / "fixtures"


def verified_bls_series() -> set[str]:
    lines = (FIXTURES / "bls_verified.txt").read_text().splitlines()
    return {line.split()[0] for line in lines if line and not line.startswith("#")}


def test_the_catalog_has_about_sixty_staples():
    assert 55 <= len(load_catalog()) <= 70


def test_every_item_has_a_base_unit_and_a_shelf_life():
    for item in load_catalog().values():
        assert item.unit in {"ct", "lb", "gal"}, item.id
        assert item.shelf_life_days > 0, item.id


def test_every_bls_series_is_one_that_was_checked():
    verified = verified_bls_series()
    for item in load_catalog().values():
        if item.bls_series:
            assert item.bls_series in verified, item.id


def test_every_bls_size_converts_to_the_items_unit():
    for item in load_catalog().values():
        if item.bls_series:
            assert parse_size(item.bls_size).unit == item.unit, item.id


def test_every_item_says_which_dunnhumby_products_count_as_it():
    for item in load_catalog().values():
        assert item.dunnhumby, item.id


def test_a_catalog_with_a_repeated_id_is_rejected(tmp_path):
    entry = '[[items]]\nid = "eggs"\nname = "eggs"\nunit = "ct"\nshelf_life_days = 35\n'
    path = tmp_path / "catalog.toml"
    path.write_text(entry + entry)
    with pytest.raises(ValueError, match="eggs"):
        load_catalog(path)
