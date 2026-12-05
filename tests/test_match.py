import json

from cartcheck.catalog import load_catalog
from cartcheck.db import connect
from cartcheck.match import match_items


def counting_model(answers: dict[str, str], calls: list[str]):
    def ask_model(prompt: str, schema: dict) -> str:
        name = prompt.rsplit("\n", 1)[-1]
        calls.append(name)
        return json.dumps({"item_id": answers[name]})

    return ask_model


def test_each_name_is_matched_to_a_catalog_id():
    calls = []
    model = counting_model({"GV EGGS LG 12CT": "eggs", "PAPER TOWELS": "other"}, calls)
    ids = match_items(
        ["GV EGGS LG 12CT", "PAPER TOWELS"], "Target", load_catalog(), model, connect(":memory:")
    )
    assert ids == ["eggs", "other"]


def test_the_cache_stops_a_second_model_call_for_the_same_chain_and_name():
    con, calls = connect(":memory:"), []
    model = counting_model({"GV EGGS LG 12CT": "eggs"}, calls)
    match_items(["GV EGGS LG 12CT"], "Market Basket", load_catalog(), model, con)
    assert match_items(["GV EGGS LG 12CT"], "Market Basket", load_catalog(), model, con) == ["eggs"]
    assert calls == ["GV EGGS LG 12CT"]


def test_the_same_name_at_another_chain_is_asked_again():
    con, calls = connect(":memory:"), []
    model = counting_model({"BANANAS": "bananas"}, calls)
    match_items(["BANANAS"], "Market Basket", load_catalog(), model, con)
    match_items(["BANANAS"], "Star Market", load_catalog(), model, con)
    assert len(calls) == 2


def test_a_model_answer_outside_the_catalog_becomes_other():
    model = counting_model({"KOMBUCHA": "kombucha"}, [])
    assert match_items(["KOMBUCHA"], "Whole Foods", load_catalog(), model, connect(":memory:")) == [
        "other"
    ]


def test_a_model_answer_that_is_not_json_becomes_other():
    def broken_model(prompt: str, schema: dict) -> str:
        return "eggs, I think"

    ids = match_items(["EGGS"], "Target", load_catalog(), broken_model, connect(":memory:"))
    assert ids == ["other"]


def test_the_model_is_told_to_pick_from_the_catalog_ids():
    schemas = []

    def ask_model(prompt: str, schema: dict) -> str:
        schemas.append(schema)
        return json.dumps({"item_id": "milk"})

    match_items(
        ["MB 1% MILK 1 GAL"], "Market Basket", load_catalog(), ask_model, connect(":memory:")
    )
    allowed = schemas[0]["properties"]["item_id"]["enum"]
    assert "milk" in allowed
    assert "other" in allowed
