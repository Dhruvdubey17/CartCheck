import http.client
import json
import threading
from pathlib import Path

import pytest
from test_cli import (
    EXAMPLE_CONFIG,
    GOLDEN_CONFIG,
    RECEIPTS,
    build_public_database,
    build_receipts,
    data_dir_with,
    fake_model,
)

from cartcheck.cli import load_config
from cartcheck.web import check_keys, make_server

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


@pytest.fixture
def port(tmp_path: Path):
    """A server on a free port over the golden data, run in a thread for the test."""
    data_dir = data_dir_with(tmp_path, with_keys(GOLDEN_CONFIG, KEYS))
    build_public_database(data_dir / "public.duckdb")
    build_receipts(data_dir / "cartcheck.duckdb")
    server = make_server("127.0.0.1", 0, data_dir, read_upload, fake_model())
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    thread.join()
    server.server_close()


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


def test_the_page_is_served_at_the_root_and_under_static(port):
    status, content_type, page = call(port, "GET", "/")
    assert (status, content_type) == (200, "text/html")
    assert call(port, "GET", "/static/index.html")[2] == page
    assert b"/api/plan" in page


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
