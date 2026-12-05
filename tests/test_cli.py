from pathlib import Path

import pytest

from cartcheck.cli import load_config, main

ROOT = Path(__file__).parent.parent
EXAMPLE_CONFIG = (ROOT / "config.example.toml").read_text()


def data_dir_with(tmp_path: Path, config: str) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "config.toml").write_text(config)
    return data_dir


def test_the_example_config_loads_with_its_people_stores_and_subscriptions():
    config = load_config(ROOT / "config.example.toml")
    alex = config.people["alex"]
    assert (alex.shop_day, alex.subscriptions, alex.cents_per_hour) == ("sunday", (), 1500)
    assert [store.chain for store in config.stores] == [
        "Market Basket",
        "Trader Joe's",
        "Star Market",
        "Whole Foods",
        "Target",
    ]
    assert list(config.stores.values())[0] == "400 Somerville Ave"


def test_a_person_s_subscriptions_are_looked_up_by_name(tmp_path):
    config = EXAMPLE_CONFIG.replace("subscriptions = []", 'subscriptions = ["Amazon Prime"]')
    alex = load_config(data_dir_with(tmp_path, config) / "config.toml").people["alex"]
    [prime] = alex.subscriptions
    assert (prime.name, prime.chains, prime.delivery_fee_cents) == (
        "Amazon Prime",
        ("Whole Foods",),
        995,
    )


def test_a_missing_config_is_an_error_that_says_to_copy_the_example(tmp_path, capsys):
    assert main(["--data-dir", str(tmp_path), "needs", "alex"]) == 2
    assert "Copy config.example.toml to" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("old", "new", "named"),
    [
        ('shop_day = "sunday"', 'shop_day = "someday"', "person 1 needs shop_day"),
        ("cents_per_hour = 1500", "cents_per_hour = -5", "person 1 needs cents_per_hour"),
        ("cents_per_hour = 1500", "cents_per_hour = 15.5", "person 1 needs cents_per_hour"),
        ('name = "alex"', "", "person 1 needs name"),
        ("subscriptions = []", 'subscriptions = ["Netflix"]', "Netflix"),
        ("minutes_per_stop = 60", "", "store 1 needs minutes_per_stop"),
        ('address = "400 Somerville Ave"', 'address = ""', "store 1 needs address"),
        ('chain = "Market Basket"', "chain = true", "store 1 needs chain"),
        ("delivery_fee_cents = 995", 'delivery_fee_cents = "995"', "subscription 2 needs"),
        ('chains = ["Whole Foods"]', "chains = [3]", "subscription 2 needs chains"),
        ("checked_on = 2026-12-05", 'checked_on = "last week"', "subscription 1 needs checked_on"),
        ("[[stores]]", "[[stores]]\nnot toml", "isn't valid TOML"),
    ],
)
def test_a_bad_config_is_an_error_that_names_the_field(tmp_path, capsys, old, new, named):
    assert old in EXAMPLE_CONFIG
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG.replace(old, new, 1))
    assert main(["--data-dir", str(data_dir), "needs", "alex"]) == 2
    assert named in capsys.readouterr().err


def test_a_person_not_in_the_config_is_an_error(tmp_path, capsys):
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)
    assert main(["--data-dir", str(data_dir), "needs", "sam"]) == 2
    assert "sam isn't in" in capsys.readouterr().err
