from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from tests.conftest import make_bars
from tests.test_service import SPLITS, load
from trader import server
from trader.data import DataError, write_bars_csv
from trader.research_log import ResearchLog
from trader.server import MAX_BODY, TraderAPI, cached_loader, make_handler


@pytest.fixture
def api(tmp_path: Path) -> TraderAPI:
    return TraderAPI(load, SPLITS, ResearchLog(tmp_path / "log.jsonl"), "csv")


def call(
    api: TraderAPI, method: str, path: str, body: Any = None, auth: str | None = None
) -> tuple[int, dict[str, Any]]:
    raw = json.dumps(body).encode() if body is not None else b""
    return api.handle(method, path, raw, auth)


def test_health_and_strategies(api: TraderAPI) -> None:
    status, health = call(api, "GET", "/api/v1/health/")
    assert status == 200 and health["ok"] is True and health["schema"] == 1
    assert health["splits"]["test_start"] == SPLITS.test_start
    assert "test" not in health["periods"]
    status, cat = call(api, "GET", "/api/v1/strategies?x=1")
    assert status == 200 and cat["strategies"][0]["name"] == "sma_trend"


def test_run_and_log(api: TraderAPI) -> None:
    status, run = call(
        api, "POST", "/api/v1/runs", {"tickers": ["SPY"], "params": {"lookback": 100}}
    )
    assert status == 200 and run["logged"] is True
    status, log = call(api, "GET", "/api/v1/log")
    assert status == 200 and log["runs"] == 1 and log["recent"][0]["via"] == "app"


def test_errors(api: TraderAPI) -> None:
    assert call(api, "GET", "/nope")[0] == 404
    assert call(api, "GET", "/api/v1/runs")[0] == 405
    status, err = api.handle("POST", "/api/v1/runs", b"{not json", None)
    assert status == 400 and "not valid JSON" in err["error"]
    status, err = call(api, "POST", "/api/v1/runs", {"tickers": ["SPY"], "split": "test"})
    assert status == 400 and "locked" in err["error"]


def test_token(tmp_path: Path) -> None:
    api = TraderAPI(load, SPLITS, ResearchLog(tmp_path / "log.jsonl"), "csv", token="s3cret")
    assert call(api, "GET", "/api/v1/health")[0] == 401
    assert call(api, "GET", "/api/v1/health", auth="Bearer wrong")[0] == 401
    assert call(api, "GET", "/api/v1/health", auth="Bearer s3cret")[0] == 200


@pytest.fixture
def live(api: TraderAPI) -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_over_http(live: str) -> None:
    with urllib.request.urlopen(f"{live}/api/v1/health") as resp:
        assert resp.headers["Content-Type"] == "application/json"
        assert json.load(resp)["service"] == "trader"
    body = json.dumps({"tickers": ["SPY", "TLT"], "params": {"lookback": 50}}).encode()
    request = urllib.request.Request(f"{live}/api/v1/runs", data=body, method="POST")
    with urllib.request.urlopen(request) as resp:
        assert json.load(resp)["tickers"] == ["SPY", "TLT"]
    big = urllib.request.Request(f"{live}/api/v1/runs", data=b"x" * (MAX_BODY + 1), method="POST")
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(big)
    err.value.close()
    assert err.value.code == 413


def test_cached_loader_refreshes_stale_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    path = cache / "stooq" / "SPY.csv"
    write_bars_csv(make_bars(n=50, seed=1), path)
    calls: list[str] = []

    def fake_fetch(ticker: str) -> pd.DataFrame:
        calls.append(ticker)
        return make_bars(n=60, seed=2)

    monkeypatch.setattr("trader.data.fetch_stooq", fake_fetch)
    fresh = cached_loader("stooq", cache_dir=cache, max_age=3600)
    assert len(fresh(["SPY"]).dates) == 50 and calls == []
    os.utime(path, (0, 0))  # make the cached file look old
    assert len(fresh(["SPY"]).dates) == 60 and calls == ["SPY"]

    def offline(ticker: str) -> pd.DataFrame:
        raise OSError("no network")

    monkeypatch.setattr("trader.data.fetch_stooq", offline)
    os.utime(path, (0, 0))
    assert len(fresh(["SPY"]).dates) == 60  # stale copy beats no copy
    with pytest.raises(DataError, match="could not download"):
        fresh(["QQQ"])


def test_cached_loader_csv(tmp_path: Path) -> None:
    write_bars_csv(make_bars(n=40, seed=3), tmp_path / "SPY.csv")
    loaded = cached_loader("csv", data_dir=tmp_path)(["spy"])
    assert loaded.tickers == ["SPY"]


def test_module_exports_serve() -> None:
    assert callable(server.serve)
