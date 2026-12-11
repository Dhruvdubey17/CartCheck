from datetime import date, timedelta

from cartcheck.catalog import CatalogItem, load_catalog
from cartcheck.cycles import Prior, RunOut, predict_run_out, purchase_days, update
from cartcheck.db import connect, save_receipt
from cartcheck.needs import need_for, needs_this_week, next_shop_day
from cartcheck.receipt import LineItem, Receipt

SATURDAY = date(2026, 12, 5)
SUNDAY = date(2026, 12, 6)  # the next shop; the shop after next is 2026-12-13
EGGS = CatalogItem(id="eggs", name="eggs", unit="ct", shelf_life_days=60)


def runs_out_on(day: date) -> RunOut:
    return RunOut(median=day, low=day - timedelta(days=3), high=day + timedelta(days=3))


def test_the_next_shop_day_is_the_first_day_on_or_after_today_with_the_shop_weekday():
    assert next_shop_day(SATURDAY, "sunday") == SUNDAY
    assert next_shop_day(SUNDAY, "sunday") == SUNDAY
    assert next_shop_day(SUNDAY, "saturday") == date(2026, 12, 12)


def test_an_item_is_needed_only_when_it_runs_out_before_the_shop_after_next():
    assert need_for(EGGS, runs_out_on(date(2026, 12, 12)), 3.0, 12.0, SUNDAY) is not None
    assert need_for(EGGS, runs_out_on(date(2026, 12, 13)), 3.0, 12.0, SUNDAY) is None


def test_packs_last_from_the_run_out_until_the_shop_after_next_rounded_up():
    # Runs out on the 8th, so 5 days to cover at 2 days a pack: 2.5, rounded up to 3.
    need = need_for(EGGS, runs_out_on(date(2026, 12, 8)), 2.0, 12.0, SUNDAY)
    assert need.packs == 3
    assert need.amount == 36.0
    assert need.run_out == runs_out_on(date(2026, 12, 8))


def test_an_item_already_out_by_the_next_shop_is_covered_from_the_shop_on():
    # 7 days from the shop at 3 days a pack: 2.33, rounded up to 3.
    assert need_for(EGGS, runs_out_on(date(2026, 12, 1)), 3.0, 12.0, SUNDAY).packs == 3


def test_at_least_one_pack_is_bought():
    assert need_for(EGGS, runs_out_on(date(2026, 12, 12)), 30.0, 12.0, SUNDAY).packs == 1


def test_an_unknown_pack_size_counts_as_one_catalog_unit_per_pack():
    need = need_for(EGGS, runs_out_on(date(2026, 12, 8)), 2.0, None, SUNDAY)
    assert need.amount == 3.0


def test_packs_are_capped_so_they_are_used_up_within_the_shelf_life():
    milk = CatalogItem(id="milk", name="milk", unit="gal", shelf_life_days=4)
    # Out before the shop: 7 days at 1 day a pack is 7 packs, but only 4 keep.
    assert need_for(milk, runs_out_on(date(2026, 12, 1)), 1.0, 1.0, SUNDAY).packs == 4
    # Out 2 days after the shop: those 2 days count against the shelf life, so 2 packs keep.
    assert need_for(milk, runs_out_on(date(2026, 12, 8)), 1.0, 1.0, SUNDAY).packs == 2


def test_the_shelf_life_cap_never_goes_below_one_pack():
    bread = CatalogItem(id="bread", name="bread", unit="ct", shelf_life_days=1)
    assert need_for(bread, runs_out_on(date(2026, 12, 8)), 3.0, 1.0, SUNDAY).packs == 1


def alex_bought_eggs_milk_and_coffee_weekly():
    """Three receipts in November; the last eggs are 18 ct and the milk's size is in ounces."""
    con = connect(":memory:")
    for day, eggs in [(1, "12CT"), (8, "12CT"), (15, "18CT")]:
        lines = [
            LineItem(name="EGGS", size=eggs, price_cents=300),
            LineItem(name="MILK", size="64 OZ", price_cents=300),
            LineItem(name="COFFEE", price_cents=900),
        ]
        receipt = Receipt(
            chain="Target",
            branch="Fenway",
            bought_on=date(2026, 11, day),
            lines=lines,
            total_cents=1500,
        )
        save_receipt(con, "alex", receipt, ["eggs", "milk", "coffee"])
    bought = {item: people[1] for item, people in purchase_days(con).items()}
    return con, bought


def test_this_weeks_needs_use_the_prior_the_posterior_mean_and_the_latest_pack_size():
    con, bought = alex_bought_eggs_milk_and_coffee_weekly()
    prior = Prior(k=2.0, a=5.0, b=20.0)
    catalog = load_catalog()

    # Coffee has no prior, so it is left out.
    needs = needs_this_week(
        con, 1, bought, {"eggs": prior, "milk": prior}, catalog, SUNDAY, SATURDAY
    )

    posterior = update(prior, [7.0, 7.0])
    mean_days = posterior.k * posterior.b / (posterior.a - 1)
    eggs = need_for(
        catalog["eggs"], predict_run_out(bought["eggs"], prior), mean_days, 18.0, SUNDAY
    )
    # 64 OZ isn't in gallons, the catalog's unit for milk, so its pack size is unknown.
    milk = need_for(
        catalog["milk"], predict_run_out(bought["milk"], prior), mean_days, None, SUNDAY
    )
    assert needs == [eggs, milk]


def test_only_a_still_have_entry_after_the_last_purchase_moves_the_run_out():
    con, bought = alex_bought_eggs_milk_and_coffee_weekly()
    prior = Prior(k=2.0, a=5.0, b=20.0)
    con.execute(
        "INSERT INTO still_have VALUES (1, 'eggs', '2026-11-20'), (1, 'eggs', '2026-11-25')"
    )
    con.execute("INSERT INTO still_have VALUES (1, 'milk', '2026-11-10')")

    needs = needs_this_week(
        con, 1, bought, {"eggs": prior, "milk": prior}, load_catalog(), SUNDAY, SATURDAY
    )

    assert needs[0].run_out == predict_run_out(bought["eggs"], prior, date(2026, 11, 25))
    assert needs[1].run_out == predict_run_out(bought["milk"], prior)


def test_pack_sizes_and_still_have_entries_after_the_planning_day_are_left_out():
    con, bought = alex_bought_eggs_milk_and_coffee_weekly()
    prior = Prior(k=2.0, a=5.0, b=20.0)
    con.execute("INSERT INTO still_have VALUES (1, 'eggs', '2026-11-12')")
    # Planning on November 10: the 18 ct eggs of the 15th and the note of the 12th come later.
    through = date(2026, 11, 10)
    eggs_by_then = [(day, packs) for day, packs in bought["eggs"] if day <= through]
    monday = date(2026, 11, 16)

    [need] = needs_this_week(
        con, 1, {"eggs": eggs_by_then}, {"eggs": prior}, load_catalog(), monday, through
    )

    posterior = update(prior, [7.0])
    mean_days = posterior.k * posterior.b / (posterior.a - 1)
    run_out = predict_run_out(eggs_by_then, prior)
    assert need == need_for(load_catalog()["eggs"], run_out, mean_days, 12.0, monday)
