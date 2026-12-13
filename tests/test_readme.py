import json
import shutil
from pathlib import Path

import pytest

from cartcheck.readme import results_block, update_readme

FIXTURES = Path(__file__).parent / "fixtures" / "readme"


@pytest.fixture
def results(tmp_path):
    folder = tmp_path / "results"
    shutil.copytree(FIXTURES / "results", folder)
    return folder


def rows_from(block: str, name: str) -> list[str]:
    return [row for row in block.splitlines() if f"results/{name}.json" in row]


def test_the_results_block_is_replaced_and_the_rest_of_the_readme_is_kept(tmp_path, results):
    readme = tmp_path / "README.md"
    shutil.copy(FIXTURES / "README.md", readme)

    update_readme(readme, results)

    text = readme.read_text()
    assert "An old table" not in text
    assert text.startswith("# Fixture\n\nText before the results.\n\n<!-- results:start -->\n")
    assert text.endswith("<!-- results:end -->\n\nText after the results.\n")
    assert results_block(results) in text


def test_each_number_sits_next_to_its_simple_rule_its_count_and_its_file(results):
    [error, coverage] = rows_from(results_block(results), "cycles")
    assert "33.5 days" in error
    assert "45.5 days" in error and "40.5 days" in error
    assert "24,894 held-out gaps" in error and "2,047 households" in error
    assert "(b974374, 2026-12-05)" in error
    assert "86.8%" in coverage and "80%" in coverage

    [error, coverage] = rows_from(results_block(results), "prices")
    assert "10.25%" in error and "12.78%" in error and "60,902" in error
    assert "90.4%" in coverage

    [plan] = rows_from(results_block(results), "plan")
    assert "-3.9%" in plan and "0.0%" in plan
    assert "125 of 266 households" in plan and "141" in plan
    assert "not a savings claim" in plan
    assert "time counted" in plan


def test_every_result_from_synthetic_receipts_is_labeled_synthetic(results):
    block = results_block(results)
    rows = rows_from(block, "reading") + rows_from(block, "savings")
    assert len(rows) == 5
    assert all("synthetic" in row for row in rows)
    assert "11 of 60 receipts" in block
    assert "0.763" in block and "0.787" in block
    assert "78.9%" in block and "114 saved lines" in block


def test_a_savings_file_with_no_baskets_says_plainly_there_is_no_savings_number(results):
    [savings] = rows_from(results_block(results), "savings")
    assert "No savings number" in savings
    assert "none of 4 people had 10 receipts" in savings
    assert "None" not in savings and "null" not in savings


def test_a_savings_file_with_baskets_gives_the_mean_and_median(results):
    path = results / "savings.json"
    savings = json.loads(path.read_text())
    savings |= {"people": 3, "baskets_with_a_plan": 20, "baskets": 25}
    savings |= {"baskets_with_an_unpriced_item": 5, "items_left_out_unpriced": 7}
    savings["percent_cheaper_than_single_store"] = {"mean": 4.31, "median": 3.0}
    savings["percent_cheaper_on_groceries_alone"] = {"mean": -1.24, "median": 0.0}
    path.write_text(json.dumps(savings))

    [row] = rows_from(results_block(results), "savings")
    assert "time counted" in row
    assert "mean 4.3% cheaper, median 3.0% cheaper" in row
    assert "groceries alone: mean -1.2% cheaper, median 0.0% cheaper" in row
    assert "20 of 25 baskets" in row
    assert "7 items no store had a price for left out of 5 baskets" in row


def test_a_readme_without_the_markers_is_refused(tmp_path, results):
    readme = tmp_path / "README.md"
    readme.write_text("# No markers here\n")

    with pytest.raises(ValueError, match="results:start"):
        update_readme(readme, results)
    assert readme.read_text() == "# No markers here\n"
