import json
from datetime import date
from pathlib import Path

import duckdb
import pytest

from cartcheck.cli import load_config, main

ROOT = Path(__file__).parent.parent
EXAMPLE_CONFIG = (ROOT / "config.example.toml").read_text()
RECEIPTS = ROOT / "tests" / "fixtures" / "receipts"
CHAINS = ["market_basket", "trader_joes", "star_market", "whole_foods", "target"]
STAPLES = {
    "GV EGGS LG 12CT": "eggs",
    "MB 1% MILK 1 GAL": "milk",
    "BANANAS": "bananas",
    "WHITE BREAD 20 OZ": "white_bread",
    "CHKN THIGHS BNLS": "chicken_thighs",
    "GREEK NONFAT YOGURT 32OZ": "yogurt",
    "BANANA EACH": "bananas",
    "JASMINE RICE 2 LB": "rice",
    "EVERYTHING BAGELS 6CT": "bagels",
}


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


def read_fixture_text(image: Path) -> str:
    """A fake OCR: the image's name says which fixture receipt it shows."""
    return (RECEIPTS / f"{image.stem}.txt").read_text()


def fake_model(changes: dict[str, dict] | None = None):
    """A fake model. A receipt prompt gets that receipt's fixture JSON, with any changes given for
    its chain. A line prompt gets the staple id in STAPLES, or other."""

    def ask_model(prompt: str, schema: dict) -> str:
        if "item_id" in schema["properties"]:
            return json.dumps({"item_id": STAPLES.get(prompt.splitlines()[-1], "other")})
        for chain in CHAINS:
            if (RECEIPTS / f"{chain}.txt").read_text() in prompt:
                answer = json.loads((RECEIPTS / f"{chain}.json").read_text())
                return json.dumps(answer | (changes or {}).get(chain, {}))
        raise AssertionError("the prompt holds no fixture receipt")

    return ask_model


def images(tmp_path: Path, *names: str) -> list[Path]:
    paths = [tmp_path / f"{name}.jpg" for name in names]
    for path in paths:
        path.touch()
    return paths


def add(data_dir: Path, paths: list[Path], ask_model) -> int:
    argv = ["--data-dir", str(data_dir), "add", "alex", *map(str, paths)]
    return main(argv, read_text=read_fixture_text, ask_model=ask_model)


def saved_receipts(data_dir: Path) -> list[tuple]:
    con = duckdb.connect(str(data_dir / "cartcheck.duckdb"), read_only=True)
    rows = con.execute(
        """SELECT chain, branch, bought_on, total_cents, count(p.item_id)
           FROM receipts r JOIN purchases p ON p.receipt_id = r.id
           GROUP BY ALL ORDER BY bought_on"""
    ).fetchall()
    con.close()
    return rows


def test_add_saves_a_good_receipt_under_its_config_store_and_prints_each_line_and_staple(
    tmp_path, capsys
):
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)
    [image] = images(tmp_path, "market_basket")

    assert add(data_dir, [image], fake_model()) == 0

    assert capsys.readouterr().out == (
        f"{image}: Market Basket (Somerville), 2026-12-01, $15.17, saved\n"
        "  GV EGGS LG 12CT      $2.99  eggs\n"
        "  MB 1% MILK 1 GAL     $3.49  milk\n"
        "  BANANAS              $1.26  bananas\n"
        "  WHITE BREAD 20 OZ    $1.99  white_bread\n"
        "  CHKN THIGHS BNLS     $5.44  chicken_thighs\n"
    )
    assert saved_receipts(data_dir) == [("Market Basket", "Somerville", date(2026, 12, 1), 1517, 5)]


def test_a_receipt_whose_total_is_off_prints_the_gap_is_not_saved_and_the_rest_go_through(
    tmp_path, capsys
):
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)
    paths = images(tmp_path, "market_basket", "trader_joes")
    ask_model = fake_model({"market_basket": {"total_cents": 1617}})

    assert add(data_dir, paths, ask_model) == 2

    out = capsys.readouterr().out
    assert (
        f"{paths[0]}: not saved, lines and tax come to $15.17 but the receipt says $16.17:\n"
        "  GV EGGS LG 12CT  $2.99\n"
    ) in out
    assert f"{paths[1]}: Trader Joe's (Back Bay), 2026-12-02, $16.92, saved\n" in out
    assert saved_receipts(data_dir) == [("Trader Joe's", "Back Bay", date(2026, 12, 2), 1692, 5)]


def test_a_receipt_from_a_store_not_in_the_config_is_saved_as_read_with_a_note(tmp_path, capsys):
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)
    ask_model = fake_model({"star_market": {"branch": "1065 Commonwealth Ave"}})

    assert add(data_dir, images(tmp_path, "star_market"), ask_model) == 0

    out = capsys.readouterr().out
    assert "Star Market (1065 Commonwealth Ave), 2026-12-03, $16.55, saved" in out
    assert "No store in the config has this receipt's address, so it was saved as read." in out
    assert saved_receipts(data_dir) == [
        ("Star Market", "1065 Commonwealth Ave", date(2026, 12, 3), 1655, 5)
    ]


def test_an_image_that_is_not_there_is_an_error(tmp_path, capsys):
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)
    assert add(data_dir, [tmp_path / "market_basket.jpg"], fake_model()) == 2
    assert "market_basket.jpg: not saved, there's no file there." in capsys.readouterr().out


def test_have_saves_that_the_person_still_has_some_of_an_item_on_a_day(tmp_path, capsys):
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)

    assert main(["--data-dir", str(data_dir), "have", "alex", "eggs", "--on", "2026-12-04"]) == 0

    assert capsys.readouterr().out == "Noted: alex still had some eggs, large on 2026-12-04.\n"
    con = duckdb.connect(str(data_dir / "cartcheck.duckdb"), read_only=True)
    assert con.execute("SELECT * FROM still_have").fetchall() == [(1, "eggs", date(2026, 12, 4))]


def test_have_with_an_item_that_is_not_a_catalog_id_is_an_error_naming_the_closest(
    tmp_path, capsys
):
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)
    assert main(["--data-dir", str(data_dir), "have", "alex", "egg"]) == 2
    assert capsys.readouterr().err == "egg isn't a catalog id. The closest: eggs.\n"
