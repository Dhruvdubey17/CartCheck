"""Serves CartCheck on the local Wi-Fi: a bare page, and a JSON API over the CLI's commands.

Takes HTTP requests that carry a person's name and key, gives back JSON. Data stays on this Mac.
"""

import hmac
import json
import mimetypes
import re
import socket
import tempfile
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import BinaryIO
from urllib.parse import parse_qs, quote, urlsplit

from cartcheck.catalog import CatalogItem, load_catalog
from cartcheck.cli import (
    MIN_RECEIPTS,
    NO_STORE_NOTE,
    Config,
    have,
    load_config,
    open_public,
    plan_at_cap,
    plan_for,
    read_and_save,
    saved_receipts,
    too_few_receipts,
    weekly_needs,
)
from cartcheck.db import connect
from cartcheck.needs import next_shop_day
from cartcheck.plan import Line

MIN_KEY_LENGTH = 16
MAKE_A_KEY = """python -c "import secrets; print(secrets.token_urlsafe(16))\""""
STATIC = Path(__file__).parent / "static"
# A plain file name, so no request can reach outside the static folder.
STATIC_NAME = re.compile(r"[A-Za-z0-9_-]+\.[a-z0-9]+")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
FORBIDDEN = {"error": "unknown person or key"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
# The photo types a receipt may come in, and the file suffix each is read under.
IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/heic": ".heic"}
SERVER_FAILED = {"error": "Something went wrong on the server. The details are in its terminal."}

# Each endpoint's method and the query parameters it takes besides person.
API = {
    "/api/receipts": ("POST", set()),
    "/api/status": ("GET", set()),
    "/api/needs": ("GET", {"on"}),
    "/api/have": ("POST", {"item", "on"}),
    "/api/plan": ("GET", {"on", "max_stops"}),
}


@dataclass(frozen=True)
class App:
    data_dir: Path
    config: Config
    catalog: dict[str, CatalogItem]
    read_text: Callable[[Path], str]
    ask_model: Callable[[str, dict], str]


@dataclass(frozen=True)
class Query:
    person: str
    on: date
    item: str  # "" when not given
    max_stops: int


def check_keys(config: Config) -> None:
    """Refuses to serve unless every person has their own key of at least 16 characters."""
    for name in config.people:
        key = config.keys.get(name, "")
        if len(key) < MIN_KEY_LENGTH or key.startswith("change-me"):
            raise ValueError(
                f"In the config, {name} needs a key of at least {MIN_KEY_LENGTH} characters "
                f"that isn't the example's. Make one with: {MAKE_A_KEY}"
            )
    owners = {}
    for name, key in config.keys.items():
        if key in owners:
            raise ValueError(
                f"In the config, {owners[key]} and {name} have the same key. Give each their own."
            )
        owners[key] = name


def key_matches(keys: dict[str, str], person: str, authorization: str) -> bool:
    """Whether the Authorization header holds this person's key, as "Bearer <key>"."""
    expected = keys.get(person)
    scheme, _, given = authorization.partition(" ")
    if expected is None or scheme != "Bearer":
        return False
    # Constant time, so the time taken says nothing about how much of a guess was right.
    return hmac.compare_digest(given.encode(), expected.encode())


def read_query(params: dict[str, list[str]], allowed: set[str], stores: int) -> Query:
    """The query's values, checked. Raises ValueError naming the first bad one."""
    for name, values in params.items():
        if name != "person" and name not in allowed:
            raise ValueError(f"This endpoint doesn't take {name}.")
        if len(values) > 1:
            raise ValueError(f"{name} is given more than once.")
    given = {name: values[0] for name, values in params.items()}

    on = date.today()
    if "on" in given:
        try:
            on = date.fromisoformat(given["on"]) if DATE.fullmatch(given["on"]) else None
        except ValueError:
            on = None
        if on is None:
            raise ValueError("on needs a real date like 2026-12-11.")

    max_stops = 2  # the CLI's default
    if "max_stops" in given:
        text = given["max_stops"]
        if not re.fullmatch(r"[0-9]{1,2}", text) or not 1 <= int(text) <= stores:
            raise ValueError(f"max_stops needs to be a whole number from 1 to {stores}.")
        max_stops = int(text)
    return Query(given["person"], on, given.get("item", ""), max_stops)


def looks_like(image_type: str, data: bytes) -> bool:
    """Whether the bytes start the way a file of that type always does."""
    match image_type:
        case "image/jpeg":
            return data.startswith(b"\xff\xd8\xff")
        case "image/png":
            return data.startswith(b"\x89PNG\r\n\x1a\n")
        case "image/heic":
            return data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1")
    return False


def post_receipt(
    app: App, query: Query, content_type: str, content_length: str | None, body: BinaryIO
) -> tuple[int, dict]:
    """Reads one receipt photo and saves it if it adds up, as cartcheck add does."""
    image_type = content_type.split(";")[0].strip().lower()
    if image_type not in IMAGE_TYPES:
        return 415, {"error": "Upload a receipt photo as image/jpeg, image/png or image/heic."}
    if content_length is None:
        return 411, {"error": "The upload needs a Content-Length header."}
    if not re.fullmatch(r"[0-9]{1,12}", content_length):
        return 400, {"error": "Content-Length needs to be a whole number of bytes."}
    if int(content_length) > MAX_UPLOAD_BYTES:
        return 413, {"error": "A receipt photo can be at most 15 MB."}
    data = body.read(int(content_length))
    if len(data) < int(content_length) or not looks_like(image_type, data):
        return 400, {"error": f"The upload isn't a whole {image_type} image."}

    # The photo is on disk only while it's read, in a private folder removed straight after.
    with tempfile.TemporaryDirectory() as folder, connect(app.data_dir / "cartcheck.duckdb") as con:
        image = Path(folder) / f"receipt{IMAGE_TYPES[image_type]}"
        image.write_bytes(data)
        try:
            receipt, item_ids, known = read_and_save(
                con, query.person, image, app.config.stores, app.read_text, app.ask_model
            )
        except ValueError as error:
            return 200, {"saved": False, "error": str(error)}
    lines = [
        {"name": line.name, "price_cents": line.price_cents, "item_id": item_id}
        for line, item_id in zip(receipt.lines, item_ids, strict=True)
    ]
    return 200, {
        "saved": True,
        "chain": receipt.chain,
        "branch": receipt.branch,
        "bought_on": str(receipt.bought_on),
        "total_cents": receipt.total_cents,
        "lines": lines,
        "note": "" if known else NO_STORE_NOTE,
    }


def get_status(app: App, query: Query) -> tuple[int, dict]:
    with connect(app.data_dir / "cartcheck.duckdb") as con:
        _, saved = saved_receipts(con, query.person)
    return 200, {
        "person": query.person,
        "receipts": saved,
        "receipts_needed": max(0, MIN_RECEIPTS - saved),
    }


def too_few(person: str, saved: int) -> tuple[int, dict]:
    return 409, {
        "error": too_few_receipts(person, saved),
        "receipts_needed": MIN_RECEIPTS - saved,
    }


def get_needs(app: App, query: Query) -> tuple[int, dict]:
    """The list for the person's next shop day ("on"), as cartcheck needs prints it."""
    with connect(app.data_dir / "cartcheck.duckdb") as con, open_public(app.data_dir) as public:
        person_id, saved = saved_receipts(con, query.person)
        if saved < MIN_RECEIPTS:
            return too_few(query.person, saved)
        next_shop = next_shop_day(query.on, app.config.people[query.person].shop_day)
        needs, left_out = weekly_needs(con, public, person_id, query.on, next_shop, app.catalog)
    items = [
        {
            "item_id": need.item_id,
            "name": app.catalog[need.item_id].name,
            "packs": need.packs,
            "run_out": str(need.run_out.median),
            "low": str(need.run_out.low),
            "high": str(need.run_out.high),
        }
        for need in needs
    ]
    return 200, {"on": str(next_shop), "items": items, "left_out": left_out}


def post_have(app: App, query: Query) -> tuple[int, dict]:
    if not query.item:
        return 400, {"error": "have needs item, a catalog id like eggs."}
    try:
        with connect(app.data_dir / "cartcheck.duckdb") as con:
            have(con, query.person, query.item, query.on, app.catalog)
    except ValueError as error:
        return 400, {"error": str(error)}
    return 200, {"item_id": query.item, "checked_on": str(query.on)}


def line_json(line: Line, on: date, catalog: dict[str, CatalogItem]) -> dict:
    return {
        "item_id": line.item_id,
        "name": catalog[line.item_id].name,
        "cents": line.cents,
        "low_cents": line.low_cents,
        "high_cents": line.high_cents,
        "source": line.source,
        "last_seen": str(line.last_seen) if line.last_seen else None,
        "days_old": (on - line.last_seen).days if line.last_seen else None,
    }


def get_plan(app: App, query: Query) -> tuple[int, dict]:
    """Where to buy the list for the next shop day ("on"), as cartcheck plan prints it."""
    person = app.config.people[query.person]
    with connect(app.data_dir / "cartcheck.duckdb") as con, open_public(app.data_dir) as public:
        person_id, saved = saved_receipts(con, query.person)
        if saved < MIN_RECEIPTS:
            return too_few(query.person, saved)
        next_shop = next_shop_day(query.on, person.shop_day)
        needs, _ = weekly_needs(con, public, person_id, query.on, next_shop, app.catalog)
        if not needs:
            return 200, {
                "on": str(next_shop),
                "stops": [],
                "total_cents": 0,
                "low_cents": 0,
                "high_cents": 0,
                "time_cents": 0,
                "max_stops": query.max_stops,
                "one_more_stop_saves_cents": None,
                "single_store": None,
            }
        try:
            # One stop more than the cap, so the answer can say what that stop would save.
            stores = list(app.config.stores)
            week = plan_for(
                con, public, person, needs, stores, query.on, query.max_stops + 1, app.catalog
            )
            plan, saving = plan_at_cap(query.person, week)
        except ValueError as error:
            return 422, {"error": str(error)}

    stops = [
        {
            "chain": order.chain,
            "branch": order.branch,
            "delivered_by": order.delivered_by,
            "subtotal_cents": sum(line.cents for line in order.lines),
            "fee_cents": order.fee_cents,
            "lines": [line_json(line, query.on, app.catalog) for line in order.lines],
        }
        for order in plan.orders
    ]
    single_store = None
    if week.single_store is not None:
        [order] = week.single_store.orders
        single_store = {
            "chain": order.chain,
            "branch": order.branch,
            "total_cents": week.single_store.total_cents,
        }
    return 200, {
        "on": str(next_shop),
        "stops": stops,
        "total_cents": plan.total_cents,
        "low_cents": plan.low_cents,
        "high_cents": plan.high_cents,
        "time_cents": plan.time_cents,
        "max_stops": query.max_stops,
        "one_more_stop_saves_cents": saving if saving > 0 else None,
        "single_store": single_store,
    }


def static_file(path: str) -> Path | None:
    """The file a page path names: / is index.html, /static/<name> is that file. Else None."""
    if path == "/":
        return STATIC / "index.html"
    name = path.removeprefix("/static/")
    if name == path or not STATIC_NAME.fullmatch(name) or not (STATIC / name).is_file():
        return None
    return STATIC / name


# http.server's way to answer requests is to subclass its handler. This is the only subclass.
class Handler(BaseHTTPRequestHandler):
    timeout = 60  # seconds one slow client may hold the server, which answers one at a time

    def do_GET(self) -> None:  # noqa: N802 (the name http.server calls)
        self.answer("GET")

    def do_POST(self) -> None:  # noqa: N802
        self.answer("POST")

    def answer(self, method: str) -> None:
        url = urlsplit(self.path)
        if not url.path.startswith("/api/"):
            self.send_static(method, url.path)
            return
        if url.path not in API:
            self.send_json(404, {"error": "There's no such endpoint."})
            return
        wanted, allowed = API[url.path]
        if method != wanted:
            self.send_json(405, {"error": f"{url.path} takes {wanted}."})
            return

        app = self.server.app
        params = parse_qs(url.query, keep_blank_values=True)
        person = params.get("person", [""])[0]
        if not key_matches(app.config.keys, person, self.headers.get("Authorization", "")):
            self.send_json(403, FORBIDDEN)
            return
        try:
            query = read_query(params, allowed, len(app.config.stores))
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return

        try:
            match url.path:
                case "/api/receipts":
                    status, body = post_receipt(
                        app,
                        query,
                        self.headers.get("Content-Type", ""),
                        self.headers.get("Content-Length"),
                        self.rfile,
                    )
                case "/api/status":
                    status, body = get_status(app, query)
                case "/api/needs":
                    status, body = get_needs(app, query)
                case "/api/have":
                    status, body = post_have(app, query)
                case "/api/plan":
                    status, body = get_plan(app, query)
        except Exception:
            traceback.print_exc()  # to the terminal running serve, never to the client
            status, body = 500, SERVER_FAILED
        self.send_json(status, body)

    def send_static(self, method: str, path: str) -> None:
        file = static_file(path)
        if file is None:
            self.send_json(404, {"error": "There's no such page."})
            return
        if method != "GET":
            self.send_json(405, {"error": "Pages take GET."})
            return
        data = file.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(file.name)[0])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")  # one person's list stays off shared caches
        self.end_headers()
        self.wfile.write(data)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """http.server's own errors (a bad request line, an unknown method) as JSON too."""
        self.send_json(code, {"error": message or HTTPStatus(code).phrase})


def make_server(
    host: str,
    port: int,
    data_dir: Path,
    read_text: Callable[[Path], str],
    ask_model: Callable[[str, dict], str],
) -> HTTPServer:
    """A server for the config's people. Raises ValueError if the config or data isn't ready."""
    config = load_config(data_dir / "config.toml")
    check_keys(config)
    # Fail now, with the CLI's sentence, rather than on every request.
    open_public(data_dir).close()
    # One request at a time on purpose: this Mac runs one model call at a time.
    try:
        server = HTTPServer((host, port), Handler)
    except OSError as error:
        message = f"Can't serve on {host}:{port}: {error.strerror}. Try another --port."
        raise ValueError(message) from error
    server.app = App(data_dir, config, load_catalog(), read_text, ask_model)
    return server


def lan_address() -> str:
    """This Mac's address on the local network, for the links."""
    # Connecting a UDP socket only picks the network to use. No packet is sent.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.168.0.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def serve(
    host: str,
    port: int,
    data_dir: Path,
    read_text: Callable[[Path], str],
    ask_model: Callable[[str, dict], str],
) -> None:
    """Prints each person's link, then answers requests until Ctrl-C."""
    server = make_server(host, port, data_dir, read_text, ask_model)
    shown = lan_address() if host == "0.0.0.0" else host
    base = f"http://{shown}:{server.server_address[1]}"
    print(f"CartCheck is serving {data_dir} at {base} (one request at a time). Ctrl-C stops it.")
    print("Send each person their own link (anyone with a link sees that person's data):")
    for name in server.app.config.people:
        key = server.app.config.keys[name]
        print(f"  {name}  {base}/#person={quote(name, safe='')}&key={quote(key, safe='')}")
    # Flushed, so the links show at once even when the output goes to a file.
    print(f"To make a new key for the config: {MAKE_A_KEY}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        server.server_close()
