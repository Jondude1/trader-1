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
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from trader import __version__
from trader.data import DEFAULT_CACHE, DataError, PriceData, load_prices, load_ticker
from trader.engine import BacktestError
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
from trader.validation import Splits

MAX_BODY = 64 * 1024
STALE_AFTER = 12 * 3600  # re-download cached prices older than this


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
    ) -> None:
        self.load = load
        self.splits = splits
        self.log = log
        self.source = source
        self.token = token or None
        self.lock = RunLock()

    def authorized(self, header: str | None) -> bool:
        if self.token is None:
            return True
        expected = f"Bearer {self.token}"
        return header is not None and hmac.compare_digest(header.encode(), expected.encode())

    def handle(
        self, method: str, path: str, body: bytes, auth: str | None
    ) -> tuple[int, dict[str, Any]]:
        path = path.split("?", 1)[0].rstrip("/")
        if not self.authorized(auth):
            return HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong access token"}
        routes = {
            ("GET", "/api/v1/health"): self.health,
            ("GET", "/api/v1/strategies"): lambda _: {"strategies": strategy_catalog()},
            ("GET", "/api/v1/log"): lambda _: log_summary(self.log),
            ("POST", "/api/v1/runs"): self.run,
        }
        route = routes.get((method, path))
        if route is None:
            known = {p for _, p in routes}
            if path in known:
                return HTTPStatus.METHOD_NOT_ALLOWED, {"error": f"{method} not allowed here"}
            return HTTPStatus.NOT_FOUND, {"error": f"no such endpoint {path}"}
        try:
            return HTTPStatus.OK, route(body)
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
