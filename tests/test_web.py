import http.client
import json
import re
import select
import signal
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import HTTPServer
from pathlib import Path

import pytest
from test_cli import (
    EXAMPLE_CONFIG,
    GOLDEN,
    GOLDEN_CONFIG,
    RECEIPTS,
    build_public_database,
    build_receipts,
    data_dir_with,
    fake_model,
)

from cartcheck.cli import NO_STORE_NOTE, load_config, main
from cartcheck.web import MAKE_A_KEY, check_keys, make_server

KEYS = {"alex": "alex-key-0123456789", "sam": "sam-key-0123456789", "jo": "jo-key-0123456789"}


def with_keys(config: str, keys: dict[str, str]) -> str:
    for name, key in keys.items():
        config = config.replace(f'name = "{name}"', f'name = "{name}"\nkey = "{key}"')
    return config


def test_each_person_s_key_is_read_from_the_config(tmp_path):
    config = load_config(data_dir_with(tmp_path, with_keys(GOLDEN_CONFIG, KEYS)) / "config.toml")
    assert config.keys == KEYS
    check_keys(config)


@pytest.mark.parametrize(
    ("keys", "named"),
    [
        ({"alex": "alex-key-0123456789", "sam": "sam-key-0123456789"}, "jo needs a key"),
        (KEYS | {"sam": "short-key"}, "sam needs a key"),
        (KEYS | {"jo": "change-me-0123456789"}, "jo needs a key"),
        (KEYS | {"jo": KEYS["sam"]}, "sam and jo have the same key"),
    ],
)
def test_serving_refuses_a_missing_short_example_or_shared_key(tmp_path, keys, named):
    config = load_config(data_dir_with(tmp_path, with_keys(GOLDEN_CONFIG, keys)) / "config.toml")
    with pytest.raises(ValueError, match=named):
        check_keys(config)


def test_a_key_that_is_not_text_is_a_config_error(tmp_path):
    config = EXAMPLE_CONFIG.replace('key = "change-me-before-serving"', "key = 1234")
    with pytest.raises(ValueError, match="person 1 needs key as text"):
        load_config(data_dir_with(tmp_path, config) / "config.toml")


def read_upload(image: Path) -> str:
    """A fake OCR: the uploaded bytes name the fixture receipt after their 3-byte JPEG header."""
    return (RECEIPTS / f"{image.read_bytes()[3:].decode()}.txt").read_text()


@contextmanager
def serving(tmp_path: Path, config: str, ask_model=None):
    """A server on a free port over the golden data, run in a thread. Gives its port."""
    data_dir = data_dir_with(tmp_path, with_keys(config, KEYS))
    build_public_database(data_dir / "public.duckdb")
    build_receipts(data_dir / "cartcheck.duckdb")
    server = make_server("127.0.0.1", 0, data_dir, read_upload, ask_model or fake_model())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def port(tmp_path: Path):
    with serving(tmp_path, GOLDEN_CONFIG) as port:
        yield port


def call(
    port: int, method: str, path: str, headers: dict[str, str] | None = None, body: bytes = b""
) -> tuple[int, str, bytes]:
    """The status, content type and body of one request."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.request(method, path, body=body or None, headers=headers or {})
    response = connection.getresponse()
    answer = (response.status, response.getheader("Content-Type"), response.read())
    connection.close()
    return answer


def api(port: int, method: str, path: str, key: str | None, **kwargs) -> tuple[int, dict]:
    """Calls the API as the holder of key, and decodes the JSON answer."""
    headers = kwargs.pop("headers", {}) | ({"Authorization": f"Bearer {key}"} if key else {})
    status, content_type, body = call(port, method, path, headers, **kwargs)
    assert content_type == "application/json"
    return status, json.loads(body)


def test_status_says_how_many_receipts_the_person_has_and_how_many_more_are_needed(port):
    assert api(port, "GET", "/api/status?person=alex", KEYS["alex"]) == (
        200,
        {"person": "alex", "receipts": 12, "receipts_needed": 0},
    )
    assert api(port, "GET", "/api/status?person=jo", KEYS["jo"]) == (
        200,
        {"person": "jo", "receipts": 3, "receipts_needed": 7},
    )


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("/api/status?person=alex", "alex-key-wrong-wrong"),
        ("/api/status?person=alex", None),
        ("/api/status?person=sam", KEYS["alex"]),
        ("/api/status?person=nobody", KEYS["alex"]),
        ("/api/status", KEYS["alex"]),
        ("/api/needs?person=sam&on=2026-09-27", KEYS["alex"]),
        ("/api/plan?person=sam&on=2026-09-27", KEYS["alex"]),
        ("/api/have?person=sam&item=eggs", KEYS["alex"]),
        ("/api/receipts?person=sam", KEYS["alex"]),
    ],
)
def test_a_wrong_or_missing_key_or_another_person_s_name_gets_403_and_nothing_more(port, path, key):
    method = "POST" if "have" in path or "receipts" in path else "GET"
    assert api(port, method, path, key) == (403, {"error": "unknown person or key"})


def test_a_key_must_come_as_a_bearer_token(port):
    headers = {"Authorization": KEYS["alex"]}
    assert api(port, "GET", "/api/status?person=alex", None, headers=headers)[0] == 403


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ("person=alex&person=sam", "person is given more than once."),
        ("person=alex&debug=1", "This endpoint doesn't take debug."),
    ],
)
def test_a_bad_query_is_400_with_a_sentence_saying_what_is_wrong(port, query, error):
    assert api(port, "GET", f"/api/status?{query}", KEYS["alex"]) == (400, {"error": error})


def test_an_unknown_endpoint_is_404_and_the_wrong_method_is_405_both_in_json(port):
    assert api(port, "GET", "/api/nothing?person=alex", KEYS["alex"])[0] == 404
    assert api(port, "POST", "/api/status?person=alex", KEYS["alex"])[0] == 405
    assert api(port, "PUT", "/api/status?person=alex", KEYS["alex"])[0] == 501


def test_the_page_is_served_at_the_root_and_under_static_with_every_file_it_loads(port):
    status, content_type, page = call(port, "GET", "/")
    assert (status, content_type) == (200, "text/html")
    assert call(port, "GET", "/static/index.html")[2] == page
    files = re.findall(r'"(/static/[^"]+)"', page.decode())
    assert files
    for file in files:
        status, _, body = call(port, "GET", file)
        assert status == 200, file
        # The stylesheet loads the fonts.
        files += (
            re.findall(r"url\((/static/[^)]+)\)", body.decode()) if file.endswith(".css") else []
        )


@pytest.mark.parametrize(
    "path",
    [
        "/static/../web.py",
        "/static/..%2Fweb.py",
        "/static/%2e%2e/web.py",
        "/static/../../../pyproject.toml",
        "/static/",
        "/static/missing.html",
        "/web.py",
        "/../src/cartcheck/web.py",
    ],
)
def test_only_files_in_the_static_folder_are_served(port, path):
    status, content_type, body = call(port, "GET", path)
    assert (status, content_type) == (404, "application/json")
    assert b"import" not in body


def test_needs_gives_the_list_for_the_next_shop_day_with_run_out_dates_and_ranges(port):
    run_out = {"run_out": "2026-12-05", "low": "2026-12-04", "high": "2026-12-06"}
    assert api(port, "GET", "/api/needs?person=alex&on=2026-11-30", KEYS["alex"]) == (
        200,
        {
            "on": "2026-12-06",
            "items": [
                {"item_id": "bananas", "name": "bananas", "packs": 1} | run_out,
                {"item_id": "eggs", "name": "eggs, large", "packs": 1} | run_out,
                {"item_id": "milk", "name": "milk", "packs": 1} | run_out,
            ],
            "left_out": 1,
        },
    )


def test_needs_with_nothing_due_is_an_empty_list(port):
    assert api(port, "GET", "/api/needs?person=sam&on=2026-09-27", KEYS["sam"]) == (
        200,
        {"on": "2026-10-03", "items": [], "left_out": 0},
    )


@pytest.mark.parametrize("endpoint", ["needs", "plan"])
def test_needs_and_plan_under_10_receipts_are_409_with_the_cli_s_sentence(port, endpoint):
    sentence = (GOLDEN / "too_few_receipts.txt").read_text().strip()
    assert api(port, "GET", f"/api/{endpoint}?person=jo&on=2026-11-30", KEYS["jo"]) == (
        409,
        {"error": sentence, "receipts_needed": 7},
    )


@pytest.mark.parametrize("on", ["2026-13-01", "next%20week", "2026-W49-1", "20261130", ""])
def test_a_date_that_is_not_yyyy_mm_dd_is_400(port, on):
    assert api(port, "GET", f"/api/needs?person=alex&on={on}", KEYS["alex"]) == (
        400,
        {"error": "on needs a real date like 2026-12-11."},
    )


def test_have_saves_that_the_person_still_has_some_and_pushes_the_run_out_later(port):
    def eggs_run_out() -> str:
        items = api(port, "GET", "/api/needs?person=alex&on=2026-12-05", KEYS["alex"])[1]["items"]
        return next(item["run_out"] for item in items if item["item_id"] == "eggs")

    before = eggs_run_out()
    assert api(port, "POST", "/api/have?person=alex&item=eggs&on=2026-12-05", KEYS["alex"]) == (
        200,
        {"item_id": "eggs", "checked_on": "2026-12-05"},
    )
    assert eggs_run_out() > before


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ("&item=egg", "egg isn't a catalog id. The closest: eggs."),
        ("", "have needs item, a catalog id like eggs."),
    ],
)
def test_have_with_an_unknown_or_missing_item_is_400(port, query, error):
    path = f"/api/have?person=alex{query}"
    assert api(port, "POST", path, KEYS["alex"]) == (400, {"error": error})


def test_plan_gives_each_stop_its_lines_with_where_each_price_came_from_and_its_age(port):
    status, plan = api(port, "GET", "/api/plan?person=alex&on=2026-11-30", KEYS["alex"])
    assert status == 200
    # The same plan as the golden plan.txt, field by field.
    lines = [line for stop in plan["stops"] for line in stop["lines"]]
    assert [(stop["chain"], stop["branch"], stop["delivered_by"]) for stop in plan["stops"]] == [
        ("Market Basket", "Somerville", ""),
        ("Star Market", "Fenway", ""),
    ]
    assert [(stop["subtotal_cents"], stop["fee_cents"]) for stop in plan["stops"]] == [
        (438, 0),
        (329, 0),
    ]
    assert [
        (line["item_id"], line["name"], line["cents"], line["source"], line["days_old"])
        for line in lines
    ] == [
        ("bananas", "bananas", 138, "seen here", 16),
        ("eggs", "eggs, large", 300, "seen here", 16),
        ("milk", "milk", 329, "seen here", 9),
    ]
    assert [line["last_seen"] for line in lines] == ["2026-11-14", "2026-11-14", "2026-11-21"]
    assert sum(line["low_cents"] for line in lines) == plan["low_cents"] == 736
    assert sum(line["high_cents"] for line in lines) == plan["high_cents"] == 799
    assert {key: value for key, value in plan.items() if key != "stops"} == {
        "on": "2026-12-06",
        "total_cents": 767,
        "low_cents": 736,
        "high_cents": 799,
        "time_cents": 30,  # 20 and 10 minutes at 60 cents an hour
        "max_stops": 2,
        "one_more_stop_saves_cents": 20,
        "single_store": {"chain": "Market Basket", "branch": "Somerville", "total_cents": 787},
    }


def test_plan_says_nothing_when_one_more_stop_would_not_save_anything(port):
    path = "/api/plan?person=alex&on=2026-11-30&max_stops=3"
    status, plan = api(port, "GET", path, KEYS["alex"])
    assert (status, plan["max_stops"], plan["one_more_stop_saves_cents"]) == (200, 3, None)


def test_plan_with_nothing_due_has_no_stops(port):
    assert api(port, "GET", "/api/plan?person=sam&on=2026-09-27", KEYS["sam"]) == (
        200,
        {
            "on": "2026-10-03",
            "stops": [],
            "total_cents": 0,
            "low_cents": 0,
            "high_cents": 0,
            "time_cents": 0,
            "max_stops": 2,
            "one_more_stop_saves_cents": None,
            "single_store": None,
        },
    )


@pytest.mark.parametrize("max_stops", ["0", "4", "-1", "two", "1.5", ""])
def test_max_stops_outside_1_to_the_number_of_stores_is_400(port, max_stops):
    path = f"/api/plan?person=alex&on=2026-11-30&max_stops={max_stops}"
    assert api(port, "GET", path, KEYS["alex"]) == (
        400,
        {"error": "max_stops needs to be a whole number from 1 to 3."},
    )


def test_plan_with_an_item_no_store_has_a_price_for_is_422_with_the_cli_s_sentence(tmp_path):
    # A store with no sightings at all, alone in the config, can't price anything.
    only_store = GOLDEN_CONFIG[: GOLDEN_CONFIG.index("[[stores]]")] + (
        '[[stores]]\nchain = "Target"\nbranch = "Nowhere"\naddress = "1 Nowhere St"\n'
        "minutes_per_stop = 5\n"
    )
    with serving(tmp_path, only_store) as port:
        status, body = api(port, "GET", "/api/plan?person=alex&on=2026-11-30", KEYS["alex"])
    assert (status, body) == (
        422,
        {
            "error": "No store has a price yet for bananas, eggs, milk. "
            "Add a receipt from a nearby store that has it."
        },
    )


JPEG = b"\xff\xd8\xff"  # how every JPEG file starts


def upload(port: int, body: bytes, content_type: str = "image/jpeg", **headers) -> tuple:
    headers = {"Content-Type": content_type} | headers
    return api(port, "POST", "/api/receipts?person=alex", KEYS["alex"], headers=headers, body=body)


def test_an_uploaded_receipt_that_adds_up_is_saved_and_read_back_line_by_line(port):
    assert upload(port, JPEG + b"market_basket") == (
        200,
        {
            "saved": True,
            "chain": "Market Basket",
            "branch": "Somerville",
            "bought_on": "2026-12-01",
            "total_cents": 1517,
            "lines": [
                {"name": "GV EGGS LG 12CT", "price_cents": 299, "item_id": "eggs"},
                {"name": "MB 1% MILK 1 GAL", "price_cents": 349, "item_id": "milk"},
                {"name": "BANANAS", "price_cents": 126, "item_id": "bananas"},
                {"name": "WHITE BREAD 20 OZ", "price_cents": 199, "item_id": "white_bread"},
                {"name": "CHKN THIGHS BNLS", "price_cents": 544, "item_id": "chicken_thighs"},
            ],
            "note": "",
        },
    )
    assert api(port, "GET", "/api/status?person=alex", KEYS["alex"])[1]["receipts"] == 13


def test_a_receipt_from_a_store_not_in_the_config_is_saved_with_add_s_note(port):
    status, body = upload(port, JPEG + b"target")
    assert (status, body["saved"], body["chain"]) == (200, True, "Target")
    assert body["note"] == NO_STORE_NOTE


def test_a_receipt_that_does_not_add_up_is_not_saved_and_says_why_as_add_does(tmp_path):
    ask_model = fake_model({"market_basket": {"total_cents": 1617}})
    with serving(tmp_path, GOLDEN_CONFIG, ask_model) as port:
        status, body = upload(port, JPEG + b"market_basket")
        receipts = api(port, "GET", "/api/status?person=alex", KEYS["alex"])[1]["receipts"]
    assert (status, body.keys(), body["saved"], receipts) == (200, {"saved", "error"}, False, 12)
    assert body["error"].startswith(
        "lines and tax come to $15.17 but the receipt says $16.17:\n  GV EGGS LG 12CT  $2.99\n"
    )


def test_an_upload_over_15_mb_is_413_and_is_not_read(port):
    too_big = str(15 * 1024 * 1024 + 1)
    assert upload(port, b"", **{"Content-Length": too_big}) == (
        413,
        {"error": "A receipt photo can be at most 15 MB."},
    )


@pytest.mark.parametrize("content_type", ["image/gif", "text/plain", "application/json", ""])
def test_an_upload_that_is_not_a_jpeg_png_or_heic_is_415(port, content_type):
    assert upload(port, JPEG + b"market_basket", content_type) == (
        415,
        {"error": "Upload a receipt photo as image/jpeg, image/png or image/heic."},
    )


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("image/png", JPEG + b"market_basket"),
        ("image/jpeg", b"market_basket"),
        ("image/heic", JPEG),
    ],
)
def test_an_upload_whose_bytes_are_not_the_type_it_claims_is_400(port, content_type, body):
    assert upload(port, body, content_type) == (
        400,
        {"error": f"The upload isn't a whole {content_type} image."},
    )


def test_serve_prints_each_person_s_link_and_how_to_make_a_key(tmp_path, monkeypatch, capsys):
    data_dir = data_dir_with(tmp_path, with_keys(GOLDEN_CONFIG, KEYS))
    build_public_database(data_dir / "public.duckdb")
    monkeypatch.setattr(HTTPServer, "serve_forever", lambda server: None)

    argv = ["--data-dir", str(data_dir), "serve", "--host", "127.0.0.1", "--port", "0"]
    assert main(argv) == 0

    out = capsys.readouterr().out
    port = re.search(r"http://127\.0\.0\.1:(\d+) ", out).group(1)
    assert int(port) > 0
    for name, key in KEYS.items():
        assert f"  {name}  http://127.0.0.1:{port}/#person={name}&key={key}\n" in out
    assert MAKE_A_KEY in out
    assert "one request at a time" in out


def test_serve_refuses_to_start_without_keys_and_says_how_to_make_one(tmp_path, capsys):
    data_dir = data_dir_with(tmp_path, GOLDEN_CONFIG)
    build_public_database(data_dir / "public.duckdb")
    assert main(["--data-dir", str(data_dir), "serve", "--port", "0"]) == 2
    assert capsys.readouterr().err == (
        "In the config, alex needs a key of at least 16 characters that isn't the example's. "
        f"Make one with: {MAKE_A_KEY}\n"
    )


def test_serve_prints_its_links_at_once_even_when_its_output_is_not_a_terminal(tmp_path):
    data_dir = data_dir_with(tmp_path, with_keys(GOLDEN_CONFIG, KEYS))
    build_public_database(data_dir / "public.duckdb")
    argv = ["--data-dir", str(data_dir), "serve", "--host", "127.0.0.1", "--port", "0"]
    code = f"from cartcheck.cli import main; main({argv!r})"
    server = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        ready, _, _ = select.select([server.stdout], [], [], 20)
        assert ready, "serve printed nothing in 20 seconds"
        assert server.stdout.readline().startswith("CartCheck is serving")
    finally:
        server.send_signal(signal.SIGINT)
        server.wait(timeout=10)
        server.stdout.close()
