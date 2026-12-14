"""Playbook v7: the lab view — GET /api/v1/paper/lab/{name}.

One lab book in full, priced the way the scorecard prices it, so the
app can show every book's positions and trades — the crypto book's
Bitcoin included. The books are seeded and opened directly here; the
endpoint itself must never trade.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_paper import API_NOW, call, fake_signals, hold_chat
from tests.test_service import SPLITS, load
from trader.hermes import HermesClient
from trader.paper import PaperAccount
from trader.research_log import ResearchLog
from trader.server import TraderAPI

PRICES = {"SPY": 500.0, "NVDA": 200.0, "BTC-USD": 110.0, "SOL-USD": 50.0}


def fake_details(tickers: list[str]) -> dict[str, dict[str, float | None]]:
    return {t: {"price": PRICES[t], "change_pct": 0.0} for t in tickers if t in PRICES}


def make_lab_api(tmp_path: Path) -> tuple[TraderAPI, PaperAccount]:
    account = PaperAccount(tmp_path / "state.json")
    api = TraderAPI(
        load,
        SPLITS,
        ResearchLog(tmp_path / "log.jsonl"),
        "csv",
        paper=account,
        hermes=HermesClient(chat=hold_chat),
        quote_details=fake_details,
        signals_fn=fake_signals,
        now_fn=lambda: API_NOW,
    )
    return api, account


def seeded_api(tmp_path: Path) -> tuple[TraderAPI, PaperAccount]:
    """An API whose race and lab books exist, with a position in three books."""
    api, account = make_lab_api(tmp_path)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 100})
    call(api, "GET", "/api/v1/paper/scorecard")  # seeds race, variants, crypto
    account.shadow().buy("SPY", 50.0, 500.0, "champion entry", stop_price=490.0)
    account.variant_book("tight").buy("NVDA", 40.0, 200.0, "tight entry", stop_price=190.0)
    account.crypto_book().buy("BTC-USD", 55.0, 100.0, "crypto entry", stop_price=95.0)
    return api, account


def test_lab_crypto_book_is_priced_and_open(tmp_path: Path) -> None:
    api, _account = seeded_api(tmp_path)
    status, out = call(api, "GET", "/api/v1/paper/lab/crypto")
    assert status == 200
    assert out["name"] == "crypto"
    assert out["cash"] == 20.0  # 75 stake, 55 spent
    assert out["base"] == 75.0  # its own base, not the race's
    # 20 cash + 0.55 BTC at the live 110 quote (not the 100 it paid).
    assert out["value"] == 80.5
    assert out["return_pct"] == pytest.approx(80.5 / 75.0 - 1.0, abs=1e-4)
    (pos,) = out["positions"]
    assert pos["ticker"] == "BTC-USD"
    assert pos["shares"] == 0.55
    assert pos["avg_cost"] == 100.0
    assert pos["price"] == 110.0  # the crypto quote path, live
    assert pos["pnl_pct"] == pytest.approx(0.1)
    assert pos["stop_price"] == 95.0
    (trade,) = out["trades"]
    assert trade["ticker"] == "BTC-USD" and trade["reason"] == "crypto entry"
    assert out["day"] == {"buys_today": 0}


def test_lab_champion_and_challenger_books(tmp_path: Path) -> None:
    api, _account = seeded_api(tmp_path)
    status, champ = call(api, "GET", "/api/v1/paper/lab/champion")
    assert status == 200
    assert champ["base"] == 100.0  # the race's own base
    assert champ["value"] == 100.0  # 50 cash + 0.1 SPY at 500
    assert champ["return_pct"] == 0.0
    (pos,) = champ["positions"]
    assert pos["ticker"] == "SPY" and pos["price"] == 500.0 and pos["stop_price"] == 490.0

    status, tight = call(api, "GET", "/api/v1/paper/lab/tight")
    assert status == 200
    (pos,) = tight["positions"]
    assert pos["ticker"] == "NVDA" and pos["avg_cost"] == 200.0 and pos["stop_price"] == 190.0
    assert tight["trades"][0]["reason"] == "tight entry"


def test_lab_flat_book_reads_empty(tmp_path: Path) -> None:
    api, _account = seeded_api(tmp_path)
    status, runner = call(api, "GET", "/api/v1/paper/lab/runner")
    assert status == 200
    assert runner["positions"] == [] and runner["trades"] == []
    assert runner["value"] == 100.0 and runner["base"] == 100.0


def test_lab_unknown_name_is_404(tmp_path: Path) -> None:
    api, _account = seeded_api(tmp_path)
    status, err = call(api, "GET", "/api/v1/paper/lab/stranger")
    assert status == 404
    assert "stranger" in err["error"]
    status, _err = call(api, "POST", "/api/v1/paper/lab/crypto")
    assert status == 405  # the path exists; the method does not


def test_lab_response_shape_is_stable(tmp_path: Path) -> None:
    api, _account = seeded_api(tmp_path)
    status, out = call(api, "GET", "/api/v1/paper/lab/crypto")
    assert status == 200
    assert set(out) == {
        "name",
        "cash",
        "value",
        "base",
        "return_pct",
        "positions",
        "trades",
        "day",
    }
    assert set(out["positions"][0]) == {
        "ticker",
        "shares",
        "avg_cost",
        "price",
        "pnl_pct",
        "stop_price",
    }
    trade_keys = {"at", "action", "ticker", "shares", "price", "amount", "reason"}
    assert set(out["trades"][0]) >= trade_keys
    assert set(out["day"]) == {"buys_today"}


def test_lab_trades_are_the_newest_fifty(tmp_path: Path) -> None:
    api, account = seeded_api(tmp_path)
    fast = account.variant_book("fast")
    for _ in range(55):
        fast.buy("NVDA", 1.0, 200.0, "one more")
    status, out = call(api, "GET", "/api/v1/paper/lab/fast")
    assert status == 200
    assert len(out["trades"]) == 50
    assert out["trades"][0]["id"] == fast.trades(1)[0]["id"]  # newest first


def test_lab_books_answer_before_any_deposit(tmp_path: Path) -> None:
    api, _account = make_lab_api(tmp_path)
    status, out = call(api, "GET", "/api/v1/paper/lab/tight")
    assert status == 200
    assert out["name"] == "tight" and out["positions"] == [] and out["trades"] == []


def test_lab_snapshot_names_match_the_scorecard(tmp_path: Path) -> None:
    account = PaperAccount(tmp_path / "state.json")
    assert account.lab_book("nonsense") is None
    assert account.lab_snapshot("nonsense", {}) is None
    for name in ("champion", "tight", "loose", "runner", "fast", "crypto"):
        assert account.lab_book(name) is not None
