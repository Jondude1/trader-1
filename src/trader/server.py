"""A small JSON API so the phone app can run backtests on an always-on machine.

``trader serve`` is meant for a home server such as Nexus, reached from the
phone over Tailscale. It runs the same engine as the command line, records
every run in the research log, and can never open the locked test period.

Endpoints (all JSON):

* ``GET  /api/v1/health``      version, schema, split dates, price source
* ``GET  /api/v1/strategies``  runnable strategies and their default settings
* ``GET  /api/v1/log``         research log counts and newest entries
* ``POST /api/v1/runs``        run a backtest or walk-forward (see
  :class:`trader.service.RunRequest` for the fields)
* ``GET  /api/v1/paper``       the paper account Hermes manages, at live prices
* ``GET  /api/v1/paper/trades``  the paper account's trade log, newest first
* ``GET  /api/v1/paper/scorecard``  the race: real vs shadow vs SPY, plus the lab and crypto book
* ``GET  /api/v1/paper/lab/{name}``  one lab book in full: positions, stops, its trades
* ``GET  /api/v1/paper/context``  the pre-decision context for the v5 panel, read-only
* ``POST /api/v1/paper/deposit`` add fake money ($50 or $100) to the paper account
* ``POST /api/v1/paper/act``   run one Hermes decision session right now
* ``POST /api/v1/paper/panel-act``  run one four-seat panel session (v5)
* ``POST /api/v1/paper/panel-mode``  turn the v5 panel mode on or off

It listens on 127.0.0.1 unless told otherwise. To reach it from a phone, bind
it to the machine's Tailscale address (``--host 100.x.y.z``) rather than to
every network. ``--token`` (or ``TRADER_API_TOKEN``) adds a shared secret the
app sends as ``Authorization: Bearer <token>``.
"""

from __future__ import annotations

import hmac
import json
import time
from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from trader import __version__
from trader.data import DEFAULT_CACHE, DataError, PriceData, load_prices, load_ticker
from trader.engine import BacktestError
from trader.hermes import HermesClient
from trader.paper import WATCHLIST, PaperAccount, get_quote_details, now_et, prices_from_details
from trader.research_log import ResearchLog
from trader.service import (
    APP_SPLITS,
    SCHEMA_VERSION,
    PriceLoader,
    RequestError,
    RunLock,
    RunRequest,
    log_summary,
    run_request,
    strategy_catalog,
)
from trader.session import (
    SignalsFn,
    next_session_after,
    panel_context,
    parse_panel_payload,
    run_panel_session,
    run_session,
)
from trader.validation import Splits

MAX_BODY = 64 * 1024
STALE_AFTER = 12 * 3600  # re-download cached prices older than this

#: The lab-view path prefix: ``/api/v1/paper/lab/<book name>`` (Playbook v7).
LAB_PREFIX = "/api/v1/paper/lab/"


class LabNotFoundError(Exception):
    """A lab-view path named a book that does not exist: a 404, not a 400."""


def lab_name(path: str) -> str | None:
    """The book name in a lab-view path, or None when the path is not one."""
    if not path.startswith(LAB_PREFIX):
        return None
    name = path[len(LAB_PREFIX) :]
    return name if name and "/" not in name else None


def cached_loader(
    source: str,
    cache_dir: str | Path = DEFAULT_CACHE,
    data_dir: str | Path = "data",
    max_age: float = STALE_AFTER,
    now: Callable[[], float] = time.time,
) -> PriceLoader:
    """Prices from the cache, refreshed when older than ``max_age`` seconds.

    If a refresh fails (no network, source down) the older cached copy is used
    rather than failing the run.
    """

    def load(tickers: list[str]) -> PriceData:
        if source != "csv":
            for t in tickers:
                path = Path(cache_dir) / source / f"{t.upper()}.csv"
                if path.exists() and now() - path.stat().st_mtime < max_age:
                    continue
                try:
                    load_ticker(t, source=source, cache_dir=cache_dir, refresh=True)
                except Exception as exc:  # network errors come in many types
                    if not path.exists():
                        raise DataError(f"{t.upper()}: could not download prices ({exc})") from exc
        return load_prices(tickers, source=source, data_dir=data_dir, cache_dir=cache_dir)

    return load


class TraderAPI:
    """The request handling, kept apart from the socket code so it is easy to test."""

    def __init__(
        self,
        load: PriceLoader,
        splits: Splits,
        log: ResearchLog,
        source: str,
        token: str | None = None,
        paper: PaperAccount | None = None,
        hermes: HermesClient | None = None,
        quote_details: Callable[[list[str]], dict[str, dict[str, float | None]]] = (
            get_quote_details
        ),
        signals_fn: SignalsFn | None = None,
        now_fn: Callable[[], datetime] = now_et,
    ) -> None:
        self.load = load
        self.splits = splits
        self.log = log
        self.source = source
        self.token = token or None
        self.lock = RunLock()
        self._paper = paper
        self._hermes = hermes
        self.quote_details = quote_details
        self.signals_fn = signals_fn
        self.now_fn = now_fn

    @property
    def paper(self) -> PaperAccount:
        if self._paper is None:
            self._paper = PaperAccount()
        return self._paper

    @property
    def hermes(self) -> HermesClient:
        if self._hermes is None:
            self._hermes = HermesClient()
        return self._hermes

    def authorized(self, header: str | None) -> bool:
        if self.token is None:
            return True
        expected = f"Bearer {self.token}"
        return header is not None and hmac.compare_digest(header.encode(), expected.encode())

    def handle(
        self, method: str, path: str, body: bytes, auth: str | None
    ) -> tuple[int, dict[str, Any]]:
        parts = urlsplit(path)
        path = parts.path.rstrip("/")
        query = parse_qs(parts.query)
        if not self.authorized(auth):
            return HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong access token"}
        routes: dict[tuple[str, str], Callable[[bytes, dict[str, list[str]]], dict[str, Any]]] = {
            ("GET", "/api/v1/health"): lambda _b, _q: self.health(_b),
            ("GET", "/api/v1/strategies"): lambda _b, _q: {"strategies": strategy_catalog()},
            ("GET", "/api/v1/log"): lambda _b, _q: log_summary(self.log),
            ("POST", "/api/v1/runs"): lambda b, _q: self.run(b),
            ("GET", "/api/v1/paper"): lambda _b, _q: self.paper_snapshot(),
            ("GET", "/api/v1/paper/trades"): lambda _b, q: self.paper_trades(q),
            ("GET", "/api/v1/paper/scorecard"): lambda _b, _q: self.paper_scorecard(),
            ("GET", "/api/v1/paper/context"): lambda _b, _q: self.paper_context(),
            ("POST", "/api/v1/paper/deposit"): lambda b, _q: self.paper_deposit(b),
            ("POST", "/api/v1/paper/act"): lambda _b, _q: self.paper_act(),
            ("POST", "/api/v1/paper/panel-act"): lambda b, _q: self.paper_panel_act(b),
            ("POST", "/api/v1/paper/panel-mode"): lambda b, _q: self.paper_panel_mode(b),
        }
        route = routes.get((method, path))
        name = lab_name(path)
        if route is None and not (method == "GET" and name is not None):
            known = {p for _, p in routes}
            if path in known or name is not None:
                return HTTPStatus.METHOD_NOT_ALLOWED, {"error": f"{method} not allowed here"}
            return HTTPStatus.NOT_FOUND, {"error": f"no such endpoint {path}"}
        try:
            if route is not None:
                return HTTPStatus.OK, route(body, query)
            return HTTPStatus.OK, self.paper_lab(name or "")
        except LabNotFoundError as exc:
            return HTTPStatus.NOT_FOUND, {"error": str(exc)}
        except (RequestError, DataError, BacktestError, ValueError) as exc:
            return HTTPStatus.BAD_REQUEST, {"error": str(exc)}

    def health(self, _: bytes) -> dict[str, Any]:
        return {
            "ok": True,
            "service": "trader",
            "version": __version__,
            "schema": SCHEMA_VERSION,
            "source": self.source,
            "splits": {
                "validation_start": self.splits.validation_start,
                "test_start": self.splits.test_start,
            },
            "periods": list(APP_SPLITS),
        }

    def run(self, body: bytes) -> dict[str, Any]:
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            raise RequestError("the request body is not valid JSON") from None
        req = RunRequest.from_dict(data)
        with self.lock:
            return run_request(req, self.load, self.splits, self.log, self.source)

    # -- the paper account --------------------------------------------------

    def _paper_quotes(self) -> dict[str, float]:
        tickers = list(dict.fromkeys([*WATCHLIST, *self.paper.held_tickers()]))
        return prices_from_details(self.quote_details(tickers))

    def paper_snapshot(self) -> dict[str, Any]:
        nxt = next_session_after(now_et()).isoformat(timespec="seconds")
        return self.paper.snapshot(self._paper_quotes(), next_session_at=nxt)

    def paper_trades(self, query: dict[str, list[str]]) -> dict[str, Any]:
        raw = query.get("limit", ["50"])[0]
        try:
            limit = int(raw)
        except ValueError:
            raise RequestError("limit must be a whole number") from None
        if not 1 <= limit <= 500:
            raise RequestError("limit must be between 1 and 500")
        return {"trades": self.paper.trades(limit)}

    def paper_deposit(self, body: bytes) -> dict[str, Any]:
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            raise RequestError("the request body is not valid JSON") from None
        if not isinstance(data, dict):
            raise RequestError("the request body must be a JSON object")
        # The race starts from the value *before* this deposit lands, and
        # the deposit itself is then mirrored into both rival lines.
        quotes = self._paper_quotes()
        before = self.paper.snapshot(quotes)
        self.paper.deposit(data.get("amount"))
        self.paper.ensure_race(float(before["total_value"]), quotes.get("SPY"), self.now_fn())
        self.paper.mirror_deposit(float(data["amount"]), quotes.get("SPY"))
        return self.paper_snapshot()

    def _all_book_quotes(self) -> dict[str, float]:
        """Quotes covering every book: the real account, the lab, crypto.

        The watchlist and the real holdings come first; whatever the
        shadow, challenger and crypto books hold is fetched on top —
        crypto tickers are in no watchlist, so without this the lab
        books would be valued at stale last prices.
        """
        quotes = self._paper_quotes()
        extra = [
            t
            for _name, book in self.paper.lab_books()
            for t in book.held_tickers()
            if t not in quotes
        ]
        extra += [t for t in self.paper.crypto_book().held_tickers() if t not in quotes]
        if extra:
            quotes.update(prices_from_details(self.quote_details(extra)))
        return quotes

    def _ensure_books(self, quotes: dict[str, float]) -> None:
        """Seed the race and every lab book that has not started yet."""
        before = self.paper.snapshot(quotes)
        self.paper.ensure_race(float(before["total_value"]), quotes.get("SPY"), self.now_fn())
        self.paper.ensure_variants(float(before["total_value"]), self.now_fn())
        self.paper.ensure_crypto(self.now_fn())

    def paper_scorecard(self) -> dict[str, Any]:
        quotes = self._all_book_quotes()
        self._ensure_books(quotes)
        return self.paper.scorecard(quotes)

    def paper_lab(self, name: str) -> dict[str, Any]:
        """One lab book in full (Playbook v7), priced like the scorecard.

        Read-only in the same sense the scorecard read is: the books are
        seeded if they have not started, and valued at live quotes —
        nothing trades. An unknown name is a 404.
        """
        if self.paper.lab_book(name) is None:
            raise LabNotFoundError(f"no lab book named {name}")
        quotes = self._all_book_quotes()
        self._ensure_books(quotes)
        detail = self.paper.lab_snapshot(name, quotes)
        if detail is None:  # pragma: no cover - the name was checked above
            raise LabNotFoundError(f"no lab book named {name}")
        return detail

    def paper_act(self) -> dict[str, Any]:
        with self.lock:
            session = run_session(
                self.paper,
                self.hermes,
                quotes_fn=self.quote_details,
                signals_fn=self.signals_fn,
                now=self.now_fn(),
            )
        return {"session": session, "snapshot": self.paper_snapshot()}

    # -- the Playbook v5 panel ----------------------------------------------

    def paper_context(self) -> dict[str, Any]:
        """The panel's pre-decision context; read-only, never trades."""
        return panel_context(
            self.paper,
            quotes_fn=self.quote_details,
            signals_fn=self.signals_fn,
            now=self.now_fn(),
        )

    def paper_panel_act(self, body: bytes) -> dict[str, Any]:
        """Run one panel session from the seats' votes and their decision.

        The payload is validated strictly (:func:`parse_panel_payload`)
        and the consensus is verified in code inside the session; the
        response is the same shape as ``paper_act``'s.
        """
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            raise RequestError("the request body is not valid JSON") from None
        panel = parse_panel_payload(data)
        with self.lock:
            session = run_panel_session(
                self.paper,
                panel,
                quotes_fn=self.quote_details,
                signals_fn=self.signals_fn,
                now=self.now_fn(),
            )
        return {"session": session, "snapshot": self.paper_snapshot()}

    def paper_panel_mode(self, body: bytes) -> dict[str, Any]:
        """Persist the panel switch: ``{"enabled": bool}`` in, the flag out."""
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            raise RequestError("the request body is not valid JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
            raise RequestError('panel-mode needs a JSON object like {"enabled": true}')
        return {"panel_mode": self.paper.set_panel_mode(data["enabled"])}


def make_handler(api: TraderAPI) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"trader/{__version__}"

        def _reply(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._reply(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "request too large"})
                return
            body = self.rfile.read(length) if length else b""
            try:
                status, payload = api.handle(
                    method, self.path, body, self.headers.get("Authorization")
                )
            except Exception as exc:  # pragma: no cover - last-resort guard
                self.log_error("run failed: %r", exc)
                status, payload = HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "the run failed"}
            self._reply(status, payload)

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

    return Handler


def serve(api: TraderAPI, host: str, port: int) -> None:  # pragma: no cover - blocks
    httpd = ThreadingHTTPServer((host, port), make_handler(api))
    print(f"trader API on http://{host}:{port}/api/v1/health  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
