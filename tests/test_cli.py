import json
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pytest

from cartcheck import backtest, public_data, readme
from cartcheck.cli import load_config, main
from cartcheck.db import connect, save_receipt
from cartcheck.read import merge_price_rows
from cartcheck.receipt import LineItem, Receipt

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
            if merge_price_rows((RECEIPTS / f"{chain}.txt").read_text()) in prompt:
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


# The golden tests: three people near three stores, a tiny public database, fixed dates.
GOLDEN = ROOT / "tests" / "fixtures" / "golden"
GOLDEN_CONFIG = """
[[people]]
name = "alex"
shop_day = "sunday"
subscriptions = []
cents_per_hour = 60

[[people]]
name = "sam"
shop_day = "saturday"
subscriptions = []
cents_per_hour = 60

[[people]]
name = "jo"
shop_day = "sunday"
subscriptions = []
cents_per_hour = 60

[[stores]]
chain = "Market Basket"
branch = "Somerville"
address = "400 Somerville Ave"
minutes_per_stop = 20

[[stores]]
chain = "Star Market"
branch = "Fenway"
address = "33 Kilmarnock St"
minutes_per_stop = 10

[[stores]]
chain = "Trader Joe's"
branch = "Back Bay"
address = "899 Boylston St"
minutes_per_stop = 15
"""

# What alex pays for a pack at each store: eggs 12 ct, milk 1 gal, bananas 2 lb.
ALEX_PRICES = {
    "Market Basket": {"eggs": 300, "milk": 349, "bananas": 138},
    "Star Market": {"eggs": 348, "milk": 329, "bananas": 158},
    "Trader Joe's": {"eggs": 336, "milk": 359, "bananas": 118},
}
ALEX_STORES = [
    ("Market Basket", "Somerville"),
    ("Star Market", "Fenway"),
    ("Trader Joe's", "Back Bay"),
]
SIZES = {"eggs": "12CT", "milk": "1 GAL", "bananas": "2 LB", "rice": "2 LB", "coffee": "12 OZ"}

# Days between one dunnhumby household's purchases of an item, for four households.
PUBLIC_GAPS = {
    "eggs": [[9, 11, 10, 12, 8], [12, 14, 11, 13], [8, 10, 9, 11, 8, 10], [14, 12, 15]],
    "milk": [[7, 9, 8, 10, 7], [10, 12, 9, 11], [6, 8, 7, 9, 6, 8], [12, 10, 13]],
    "bananas": [[8, 10, 9, 11, 7], [11, 13, 10, 12], [7, 9, 8, 10, 7, 9], [13, 11, 14]],
    "rice": [[28, 30, 26], [35, 31, 33], [25, 27, 29, 24], [30, 32]],
}
# Shelf prices per pack in the public data, taken in turn: eggs 12 ct, milk 1 gal, the rest 2 lb.
PUBLIC_PRICES = {
    "eggs": [299, 309, 289, 319],
    "milk": [329, 339, 319, 349, 335],
    "bananas": [118, 122, 114, 126],
    "rice": [398, 418, 388, 408],
}
PUBLIC_SIZES = {
    "eggs": (12.0, "ct"),
    "milk": (1.0, "gal"),
    "bananas": (2.0, "lb"),
    "rice": (2.0, "lb"),
}


def build_public_database(path: Path) -> None:
    """dunnhumby's shape: households as people, one basket per purchase, stores 1 and 2."""
    con = connect(path)
    basket = 0
    for item_id, households in PUBLIC_GAPS.items():
        amount, unit = PUBLIC_SIZES[item_id]
        for household, gaps in enumerate(households, start=1):
            day = date(2017, 1, 1)
            for gap in [0, *gaps]:
                day += timedelta(days=gap)
                cents = PUBLIC_PRICES[item_id][basket % len(PUBLIC_PRICES[item_id])]
                con.execute(
                    """INSERT INTO receipts
                       VALUES ($id, $household, 'dunnhumby', $store, $day, $cents)""",
                    {
                        "id": basket,
                        "household": household,
                        "store": str(1 + basket % 2),
                        "day": day,
                        "cents": cents,
                    },
                )
                con.execute(
                    """INSERT INTO purchases
                       VALUES ($id, $item_id, $product, 1, $amount, $unit, $cents, false)""",
                    {
                        "id": basket,
                        "item_id": item_id,
                        "product": f"{item_id} product",
                        "amount": amount,
                        "unit": unit,
                        "cents": cents,
                    },
                )
                basket += 1
    con.close()


def save(con, person: str, store: tuple[str, str], day: date, items: dict[str, int]) -> None:
    lines = [
        LineItem(name=item_id.upper(), size=SIZES[item_id], price_cents=cents)
        for item_id, cents in items.items()
    ]
    receipt = Receipt(
        chain=store[0],
        branch=store[1],
        bought_on=day,
        lines=lines,
        total_cents=sum(items.values()),
    )
    save_receipt(con, person, receipt, list(items))


def build_receipts(path: Path) -> None:
    """alex: 12 weekly receipts, taking turns at the three stores, with coffee twice.
    sam: 10 receipts, rice every 4 weeks. jo: 3 receipts."""
    con = connect(path)
    for week in range(12):
        store = ALEX_STORES[week % 3]
        items = dict(ALEX_PRICES[store[0]])
        if week in (0, 6):
            items["coffee"] = 899
        save(con, "alex", store, date(2026, 9, 12) + timedelta(weeks=week), items)
    for month in range(10):
        save(
            con,
            "sam",
            ALEX_STORES[0],
            date(2026, 1, 17) + timedelta(weeks=4 * month),
            {"rice": 398},
        )
    for week in range(3):
        save(con, "jo", ALEX_STORES[2], date(2026, 11, 7) + timedelta(weeks=week), {"bananas": 118})
    con.close()


@pytest.fixture
def golden_data_dir(tmp_path: Path) -> Path:
    data_dir = data_dir_with(tmp_path, GOLDEN_CONFIG)
    build_public_database(data_dir / "public.duckdb")
    build_receipts(data_dir / "cartcheck.duckdb")
    return data_dir


@pytest.mark.parametrize(
    ("argv", "code", "golden"),
    [
        (["needs", "alex", "--on", "2026-11-30"], 0, "needs.txt"),
        (["needs", "sam", "--on", "2026-09-27"], 1, "needs_nothing_due.txt"),
        (["needs", "jo", "--on", "2026-11-30"], 2, "too_few_receipts.txt"),
        (["plan", "alex", "--on", "2026-11-30"], 0, "plan.txt"),
        (["plan", "sam", "--on", "2026-09-27"], 1, "needs_nothing_due.txt"),
        (["plan", "jo", "--on", "2026-11-30"], 2, "too_few_receipts.txt"),
    ],
)
def test_the_output_matches_the_golden_file(golden_data_dir, capsys, argv, code, golden):
    assert main(["--data-dir", str(golden_data_dir), *argv]) == code
    captured = capsys.readouterr()
    assert captured.out + captured.err == (GOLDEN / golden).read_text()


def test_the_plan_says_when_one_more_stop_would_not_be_worth_it(golden_data_dir, capsys):
    argv = ["--data-dir", str(golden_data_dir), "plan", "alex", "--on", "2026-11-30"]
    assert main([*argv, "--max-stops", "3"]) == 0
    first_line = capsys.readouterr().out.splitlines()[0]
    assert first_line == (
        "Plan for alex, week of 2026-12-06 "
        "(one more stop wouldn't save enough to be worth the trip)"
    )


def test_max_stops_below_one_is_an_error(golden_data_dir, capsys):
    assert main(["--data-dir", str(golden_data_dir), "plan", "alex", "--max-stops", "0"]) == 2
    assert capsys.readouterr().err == "--max-stops needs to be 1 or more.\n"


def test_needs_without_the_public_data_says_to_fetch_it(golden_data_dir, capsys):
    (golden_data_dir / "public.duckdb").unlink()
    assert main(["--data-dir", str(golden_data_dir), "needs", "alex"]) == 2
    assert "Run cartcheck fetch first." in capsys.readouterr().err


def test_fetch_downloads_the_public_data_into_the_data_dir(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(public_data, "fetch", lambda *args: calls.append(args))

    assert main(["--data-dir", str(tmp_path), "fetch"]) == 0

    [(data_dir, catalog)] = calls
    assert data_dir == tmp_path
    assert "eggs" in catalog
    assert capsys.readouterr().out == f"Saved the public data to {tmp_path / 'public.duckdb'}.\n"


def test_backtest_runs_with_the_example_config_s_stop_times_and_person(
    tmp_path, monkeypatch, capsys
):
    calls = []
    monkeypatch.setattr(backtest, "write_results", lambda *args: calls.append(args))
    connect(tmp_path / "public.duckdb").close()

    assert main(["--data-dir", str(tmp_path), "backtest"]) == 0

    [(_, results_dir, minutes_per_stop, cents_per_hour, shop_day)] = calls
    assert results_dir == Path("results")
    assert minutes_per_stop == [60, 30, 25, 15, 25]
    assert (cents_per_hour, shop_day) == (1500, "sunday")
    assert capsys.readouterr().out == (
        "Wrote results/cycles.json, results/prices.json and results/plan.json.\n"
    )


def test_backtest_reading_reads_the_receipts_folder_with_the_real_reader_and_model(
    tmp_path, monkeypatch, capsys
):
    calls = []
    monkeypatch.setattr(
        backtest, "backtest_reading", lambda *args: calls.append(args) or {"receipts": 1}
    )
    monkeypatch.setattr(backtest, "write_result", lambda *args: calls.append(args))
    read_text, ask_model = (lambda image: ""), (lambda prompt, schema: "")

    argv = ["--data-dir", str(tmp_path), "backtest", "reading"]
    assert main(argv, read_text, ask_model) == 0

    [(receipts_dir, catalog, reader, model), written] = calls
    assert (receipts_dir, reader, model) == (tmp_path / "receipts", read_text, ask_model)
    assert "eggs" in catalog
    assert written == (Path("results"), "reading", {"receipts": 1})
    assert capsys.readouterr().out == "Wrote results/reading.json.\n"


def test_backtest_savings_plans_from_the_saved_receipts_with_the_config_s_people_and_stores(
    tmp_path, monkeypatch, capsys
):
    calls = []
    monkeypatch.setattr(
        backtest, "backtest_savings", lambda *args: calls.append(args) or {"baskets": 1}
    )
    monkeypatch.setattr(backtest, "write_result", lambda *args: calls.append(args))
    data_dir = data_dir_with(tmp_path, EXAMPLE_CONFIG)
    connect(data_dir / "public.duckdb").close()

    assert main(["--data-dir", str(data_dir), "backtest", "savings"]) == 0

    [(_, _, catalog, people, stores), written] = calls
    assert "eggs" in catalog
    assert [person.name for person in people] == ["alex"]
    assert [store.chain for store in stores][:2] == ["Market Basket", "Trader Joe's"]
    assert written == (Path("results"), "savings", {"baskets": 1})
    assert capsys.readouterr().out == "Wrote results/savings.json.\n"


def test_readme_rewrites_the_readme_s_results_from_the_results_folder(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(readme, "update_readme", lambda *args: calls.append(args))

    assert main(["readme"]) == 0

    assert calls == [(Path("README.md"), Path("results"))]
    assert capsys.readouterr().out == "Wrote the results in README.md from results/.\n"


def test_a_plan_for_an_earlier_day_uses_only_prices_seen_by_then(golden_data_dir, capsys):
    # Bananas at Trader Joe's: jo's receipt on 2026-11-21 is the last one by the 26th. alex's
    # on 2026-11-28 comes later and must not count.
    argv = ["--data-dir", str(golden_data_dir), "plan", "alex", "--on", "2026-11-26"]
    assert main([*argv, "--max-stops", "3"]) == 0
    assert "bananas, 2 lb         $1.18   seen 5 days ago here" in capsys.readouterr().out
