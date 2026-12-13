"""Writes the results table in README.md from results/*.json.

Takes the results folder and the README, and rewrites the text between the results markers, so
every number in the README's results comes from a results file.
"""

import json
from pathlib import Path

from cartcheck.cli import MIN_RECEIPTS

START = "<!-- results:start -->"
END = "<!-- results:end -->"
# cycles.json and prices.json carry no label of their own.
PUBLIC_LABEL = "dunnhumby households (public data)"


def source(name: str, numbers: dict) -> str:
    return f"`results/{name}.json` ({numbers['commit']}, {numbers['date']})"


def savings_row(savings: dict) -> list[str]:
    cheaper = savings["percent_cheaper_than_single_store"]
    groceries = savings["percent_cheaper_on_groceries_alone"]
    if cheaper["mean"] is None:
        result = "No savings number"
    else:
        result = (
            f"mean {cheaper['mean']:.1f}% cheaper, median {cheaper['median']:.1f}% cheaper; "
            f"groceries alone: mean {groceries['mean']:.1f}% cheaper, "
            f"median {groceries['median']:.1f}% cheaper"
        )
    people = savings["people"] + savings["people_under_10_receipts"]
    count = f"{savings['people'] or 'none'} of {people} people had {MIN_RECEIPTS} receipts"
    count += " that checked out"
    if savings["baskets"]:
        count += f"; {savings['baskets_with_a_plan']} of {savings['baskets']} baskets got a plan"
    if savings["items_left_out_unpriced"]:
        count += (
            f"; {savings['items_left_out_unpriced']} items no store had a price for left out of "
            f"{savings['baskets_with_an_unpriced_item']} baskets"
        )
    return [
        "Savings against the cheapest single store, time counted",
        result,
        "the cheapest single store",
        count,
        savings["label"],
        source("savings", savings),
    ]


def results_block(results: Path) -> str:
    """The results as a Markdown table: each number, its simple rule, its count and its file."""
    r = {path.stem: json.loads(path.read_text()) for path in results.glob("*.json")}
    cycles, prices, plan, reading = r["cycles"], r["prices"], r["plan"], r["reading"]

    gaps = (
        f"{cycles['held_out_gaps']:,} held-out gaps, {cycles['households']:,} households, "
        f"{cycles['items']} items"
    )
    sightings = (
        f"{prices['predictions']:,} held-out regular prices, {prices['products']:,} products, "
        f"{prices['stores']} stores, {prices['items']} items"
    )
    difference = plan["difference_from_single_store_percent"]
    staple = reading["right_staple_share"]
    rows = [
        ["Measure", "Result", "Simple rule", "Count", "Data", "From"],
        ["---"] * 6,
        [
            "Run-out date, mean absolute error",
            f"{cycles['mae_days']['model']:.1f} days",
            f"same as the last gap: {cycles['mae_days']['last_gap']:.1f} days; "
            f"the person's average gap: {cycles['mae_days']['average_gap']:.1f} days",
            gaps,
            PUBLIC_LABEL,
            source("cycles", cycles),
        ],
        [
            "Run-out 80% range, share that held",
            f"{cycles['range_80_coverage']:.1%}",
            "should hold 80%",
            gaps,
            PUBLIC_LABEL,
            source("cycles", cycles),
        ],
        [
            "Next regular price, mean absolute percentage error",
            f"{prices['mape_percent']['model']:.2f}%",
            f"same as last seen: {prices['mape_percent']['last_seen']:.2f}%",
            sightings,
            PUBLIC_LABEL,
            source("prices", prices),
        ],
        [
            "Price 80% range, share that held",
            f"{prices['range_80_coverage']:.1%}",
            "should hold 80%",
            sightings,
            PUBLIC_LABEL,
            source("prices", prices),
        ],
        [
            "Plan against the cheapest single store, time counted (negative is cheaper)",
            f"mean {difference['mean']:+.1f}%, median {difference['median']:+.1f}%",
            "the cheapest single store",
            f"{plan['households_with_a_plan']} of {plan['households_tried']} households got a "
            f"plan; {plan['households_with_an_unpriced_item']} stopped on an item with no price",
            plan["label"],
            source("plan", plan),
        ],
        [
            "Receipts whose total checked out",
            f"{reading['receipts_saved']} of {reading['receipts']} receipts "
            f"({reading['total_checks_share']:.1%})",
            "no simple rule",
            f"{reading['receipts']} receipt images",
            reading["label"],
            source("reading", reading),
        ],
        [
            "Lines read right (precision, recall)",
            f"{reading['line_precision']:.3f}, {reading['line_recall']:.3f}",
            "no simple rule",
            f"{reading['correct_lines']} right of {reading['read_lines']} read and "
            f"{reading['truth_lines']} printed",
            reading["label"],
            source("reading", reading),
        ],
        [
            "Saved lines matched to the right staple",
            "no number, no line was saved" if staple is None else f"{staple:.1%}",
            "no simple rule",
            f"{reading['saved_lines_scored_for_staple']} saved lines",
            reading["label"],
            source("reading", reading),
        ],
        [
            "Card-like numbers in saved lines",
            str(reading["redaction_violations"]),
            "no simple rule",
            f"{reading['receipts_saved']} saved receipts",
            reading["label"],
            source("reading", reading),
        ],
        savings_row(r["savings"]),
    ]
    return "\n".join(f"| {' | '.join(row)} |" for row in rows)


def update_readme(readme: Path, results: Path) -> None:
    """Replaces the text between the results markers in readme with the results table."""
    text = readme.read_text()
    if START not in text or END not in text:
        raise ValueError(f"{readme} needs {START} and {END} around its results.")
    before, rest = text.split(START, 1)
    _, after = rest.split(END, 1)
    readme.write_text(f"{before}{START}\n{results_block(results)}\n{END}{after}")
