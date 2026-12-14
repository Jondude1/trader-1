from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tests.test_service import SPLITS, load
from trader.hermes import HermesClient
from trader.paper import WATCHLIST, PaperAccount, get_quote_details
from trader.research_log import ResearchLog
from trader.server import TraderAPI
from trader.service import RequestError


@pytest.fixture
def account(tmp_path: Path) -> PaperAccount:
    return PaperAccount(tmp_path / "state.json")


def test_seed_state(account: PaperAccount) -> None:
    snap = account.snapshot({})
    assert snap["cash"] == 0.0 and snap["deposits_total"] == 0.0
    assert snap["positions"] == [] and snap["positions_value"] == 0.0
    assert snap["total_value"] == 0.0 and snap["total_pnl"] == 0.0
    assert snap["last_session"] is None and snap["next_session_at"] is None
    assert snap["watchlist"] == WATCHLIST
    assert account.trades() == [] and account.held_tickers() == []


def test_deposits(account: PaperAccount) -> None:
    account.deposit(50)
    account.deposit(100)
    state = account.state()
    assert state["cash"] == 150.0 and state["deposits_total"] == 150.0
    for bad in (75, 0, -50, 50.5, "50", None, True):
        with pytest.raises(RequestError):
            account.deposit(bad)
    assert account.state()["cash"] == 150.0  # failed deposits changed nothing


def test_state_survives_a_new_instance(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    PaperAccount(path).deposit(50)
    assert PaperAccount(path).state()["cash"] == 50.0
    assert json.loads(path.read_text())["deposits_total"] == 50.0


def test_buy_and_average_cost(account: PaperAccount) -> None:
    account.deposit(100)
    trade = account.buy("SPY", 100.0, 400.0, "first")
    assert trade["shares"] == 0.25 and trade["amount"] == 100.0
    assert trade["action"] == "buy" and trade["ticker"] == "SPY" and trade["id"]
    account.deposit(100)
    account.buy("spy", 100.0, 500.0, "second")  # tickers are case-insensitive
    pos = account.state()["positions"]["SPY"]
    assert pos["shares"] == 0.45
    assert pos["avg_cost"] == pytest.approx(200.0 / 0.45)  # (100 + 100) / 0.45 shares
    assert account.state()["cash"] == 0.0


def test_buy_validates(account: PaperAccount) -> None:
    account.deposit(50)
    with pytest.raises(RequestError, match="not enough cash"):
        account.buy("SPY", 100.0, 400.0, "too much")
    with pytest.raises(RequestError):
        account.buy("SPY", 0.0, 400.0, "nothing")
    with pytest.raises(RequestError):
        account.buy("SPY", 10.0, 0.0, "no price")


def test_sell_partial_and_all(account: PaperAccount) -> None:
    account.deposit(100)
    account.buy("SPY", 100.0, 400.0, "in")
    trade = account.sell("SPY", 0.1, 600.0, "trim")
    assert trade["amount"] == 60.0 and account.state()["cash"] == 60.0
    assert account.state()["positions"]["SPY"]["shares"] == 0.15
    trade = account.sell("SPY", "all", 600.0, "out")
    assert trade["shares"] == 0.15 and trade["amount"] == 90.0
    assert account.state()["positions"] == {} and account.state()["cash"] == 150.0


def test_sell_validates(account: PaperAccount) -> None:
    account.deposit(100)
    with pytest.raises(RequestError, match="holds no"):
        account.sell("SPY", 1.0, 400.0, "not held")
    account.buy("SPY", 100.0, 400.0, "in")
    with pytest.raises(RequestError, match=r"only 0\.25 shares"):
        account.sell("SPY", 1.0, 400.0, "too many")
    with pytest.raises(RequestError):
        account.sell("SPY", 0.0, 400.0, "nothing")


def test_snapshot_pnl_and_last_price(account: PaperAccount) -> None:
    account.deposit(100)
    account.deposit(100)
    account.buy("SPY", 200.0, 400.0, "in")  # 0.5 shares, cost 200
    snap = account.snapshot({"SPY": 500.0})
    (pos,) = snap["positions"]
    assert pos["price"] == 500.0 and pos["value"] == 250.0
    assert pos["pnl"] == 50.0 and pos["pnl_pct"] == 0.25  # a fraction, per app convention
    assert snap["positions_value"] == 250.0 and snap["total_value"] == 250.0
    assert snap["total_pnl"] == 50.0  # 250 total - 200 deposited
    # no fresh quote: the last known price (500 now) is used, and persisted
    snap = account.snapshot({})
    assert snap["positions"][0]["price"] == 500.0
    assert account.state()["positions"]["SPY"]["last_price"] == 500.0


def test_trades_newest_first_with_limit(account: PaperAccount) -> None:
    account.deposit(100)
    account.buy("SPY", 50.0, 400.0, "one")
    account.buy("QQQ", 50.0, 300.0, "two")
    trades = account.trades()
    assert [t["ticker"] for t in trades] == ["QQQ", "SPY"]
    assert [t["ticker"] for t in account.trades(1)] == ["QQQ"]
    assert account.trades(0) == []


def test_record_session(account: PaperAccount) -> None:
    session = account.record_session("a quiet session", 0)
    assert account.snapshot({})["last_session"] == session
    assert session["trades_made"] == 0 and session["at"]


# -- quotes -------------------------------------------------------------------


def _details(**kwargs: Any) -> dict[str, dict[str, float | None]]:
    return get_quote_details(["SPY", "QQQ", "AMD"], **kwargs)


def test_quotes_fast_info_wins() -> None:
    def fast(ticker: str) -> dict[str, float | None]:
        prices = {"SPY": (500.0, 490.0), "QQQ": (400.0, 400.0), "AMD": (100.0, 110.0)}
        price, prev = prices[ticker]
        return {"price": price, "prev_close": prev}

    out = get_quote_details(["SPY", "QQQ", "AMD"], fast_info=fast, daily_closes=lambda t: [])
    assert out["SPY"]["price"] == 500.0
    assert out["SPY"]["change_pct"] == pytest.approx(500.0 / 490.0 - 1)
    assert out["QQQ"]["change_pct"] == 0.0
    assert out["AMD"]["change_pct"] == pytest.approx(-1.0 / 11.0)


def test_quotes_fall_back_to_daily_close() -> None:
    def down(ticker: str) -> dict[str, float | None]:
        raise OSError("no fast info")

    closes = {"SPY": [480.0, 495.0], "QQQ": [390.0, 400.0], "AMD": [99.0]}
    out = _details(fast_info=down, daily_closes=lambda t: closes[t])
    no_day = {"day_open": None, "day_high": None, "day_low": None, "range_pos": None}
    assert out["SPY"] == {"price": 495.0, "change_pct": pytest.approx(495.0 / 480.0 - 1), **no_day}
    assert out["AMD"] == {"price": 99.0, "change_pct": None, **no_day}


def test_quotes_carry_the_days_range() -> None:
    def fast(ticker: str) -> dict[str, float | None]:
        return {
            "price": 500.0,
            "prev_close": 490.0,
            "day_open": 495.0,
            "day_high": 510.0,
            "day_low": 480.0,
        }

    out = get_quote_details(["SPY"], fast_info=fast, daily_closes=lambda t: [])
    spy = out["SPY"]
    assert spy["change_pct"] == pytest.approx(500.0 / 490.0 - 1)  # a fraction, not percent
    assert spy["day_open"] == 495.0 and spy["day_high"] == 510.0 and spy["day_low"] == 480.0
    assert spy["range_pos"] == pytest.approx((500.0 - 480.0) / (510.0 - 480.0), abs=1e-4)


def test_quotes_flat_day_has_no_range_position() -> None:
    def fast(ticker: str) -> dict[str, float | None]:
        return {
            "price": 500.0,
            "prev_close": 500.0,
            "day_open": 500.0,
            "day_high": 500.0,
            "day_low": 500.0,
        }

    out = get_quote_details(["SPY"], fast_info=fast, daily_closes=lambda t: [])
    assert out["SPY"]["range_pos"] is None


def test_quotes_omit_the_priceless() -> None:
    def down(ticker: str) -> dict[str, float | None]:
        raise OSError("offline")

    out = _details(fast_info=down, daily_closes=lambda t: [])
    assert out == {}


# -- the API --------------------------------------------------------------------

PRICES = {"SPY": 500.0, "QQQ": 400.0}


def fake_details(tickers: list[str]) -> dict[str, dict[str, float | None]]:
    return {t: {"price": PRICES[t], "change_pct": 1.0} for t in tickers if t in PRICES}


API_NOW = datetime(2026, 12, 14, 10, 30, tzinfo=ZoneInfo("America/New_York"))


def fake_signals(tickers: list[str], now: datetime) -> dict[str, dict[str, Any]]:
    """One qualified candidate: SPY, above its band and its VWAP at 10:30."""
    if "SPY" not in tickers:
        return {}
    return {
        "SPY": {
            "ticker": "SPY",
            "price": 500.0,
            "day_open": 490.0,
            "vwap": 495.0,
            "volume_today": 1_000_000.0,
            "ret_from_open": 0.02,
            "rs": 0.01,
            "rs_rank": 1,
            "rvol": 1.5,
            "band_pct": 0.001,
        }
    }


def make_api(tmp_path: Path, chat: Callable[[list[dict[str, str]], float], str]) -> TraderAPI:
    return TraderAPI(
        load,
        SPLITS,
        ResearchLog(tmp_path / "log.jsonl"),
        "csv",
        paper=PaperAccount(tmp_path / "state.json"),
        hermes=HermesClient(chat=chat),
        quote_details=fake_details,
        signals_fn=fake_signals,
        now_fn=lambda: API_NOW,
    )


def call(api: TraderAPI, method: str, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
    raw = json.dumps(body).encode() if body is not None else b""
    return api.handle(method, path, raw, None)


def hold_chat(messages: list[dict[str, str]], timeout: float) -> str:
    return json.dumps({"note": "Holding everything.", "decisions": []})


def test_api_paper_flow(tmp_path: Path) -> None:
    api = make_api(tmp_path, hold_chat)
    status, snap = call(api, "GET", "/api/v1/paper")
    assert status == 200 and snap["cash"] == 0.0 and snap["positions"] == []
    assert snap["next_session_at"] and snap["watchlist"] == WATCHLIST

    status, snap = call(api, "POST", "/api/v1/paper/deposit", {"amount": 50})
    assert status == 200 and snap["cash"] == 50.0 and snap["deposits_total"] == 50.0
    status, err = call(api, "POST", "/api/v1/paper/deposit", {"amount": 75})
    assert status == 400 and "$50 or $100" in err["error"]
    status, err = call(api, "POST", "/api/v1/paper/deposit", {"amount": "50"})
    assert status == 400

    status, out = call(api, "POST", "/api/v1/paper/act")
    assert status == 200 and out["session"]["note"] == "Holding everything."
    assert out["session"]["executed"] == [] and out["snapshot"]["cash"] == 50.0
    assert out["snapshot"]["last_session"]["note"] == "Holding everything."


def test_api_act_buys_and_trades_list(tmp_path: Path) -> None:
    def chat(messages: list[dict[str, str]], timeout: float) -> str:
        return json.dumps(
            {
                "note": "Starting a position.",
                "decisions": [
                    {"action": "buy", "ticker": "SPY", "amount_usd": 50, "reason": "broad"}
                ],
            }
        )

    api = make_api(tmp_path, chat)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 100})
    status, out = call(api, "POST", "/api/v1/paper/act")
    assert status == 200
    (trade,) = out["session"]["executed"]
    # Playbook v2 sizes in code: Hermes's $50 is only a cap, and the
    # 25%-of-account position cap binds at $25 of the $100 account.
    # Playbook v3 fills pay 5bp of slippage: the fill is at 500.25, not 500.
    assert trade["ticker"] == "SPY" and trade["shares"] == 0.05 and trade["price"] == 500.25
    assert trade["amount"] == 25.0
    assert out["snapshot"]["cash"] == 75.0
    assert out["snapshot"]["positions"][0]["ticker"] == "SPY"

    status, log = call(api, "GET", "/api/v1/paper/trades")
    assert status == 200 and [t["ticker"] for t in log["trades"]] == ["SPY"]
    status, log = call(api, "GET", "/api/v1/paper/trades?limit=1")
    assert status == 200 and len(log["trades"]) == 1
    status, err = call(api, "GET", "/api/v1/paper/trades?limit=abc")
    assert status == 400 and "whole number" in err["error"]


def test_api_act_hermes_down_is_a_quiet_200(tmp_path: Path) -> None:
    def down(messages: list[dict[str, str]], timeout: float) -> str:
        raise ConnectionError("athena unreachable")

    api = make_api(tmp_path, down)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 50})
    status, out = call(api, "POST", "/api/v1/paper/act")
    assert status == 200
    assert out["session"]["executed"] == []
    assert "couldn't be reached" in out["session"]["note"]


# -- Playbook v2 account bookkeeping --------------------------------------------


def test_buy_stamps_entry_metadata(account: PaperAccount) -> None:
    account.deposit(100)
    account.buy(
        "SPY",
        25,
        500,
        "test setup",
        stop_price=495,
        entry_vwap=495,
        entry_at="2026-12-14T10:30:00-05:00",
    )
    position = account.state()["positions"]["SPY"]
    assert position["entry_price"] == 500.0
    assert position["stop_price"] == 495.0
    assert position["entry_vwap"] == 495.0
    assert position["risk_per_share"] == 5.0
    assert position["entry_at"] == "2026-12-14T10:30:00-05:00"


def test_buy_without_a_stop_falls_back_to_one_percent(account: PaperAccount) -> None:
    account.deposit(100)
    account.buy("SPY", 25, 500, "test setup")
    position = account.state()["positions"]["SPY"]
    assert position["stop_price"] == 495.0
    assert position["risk_per_share"] == 5.0


def test_record_session_stores_extras_but_projects_three_fields(
    account: PaperAccount,
) -> None:
    account.deposit(50)
    record = account.record_session(
        "busy",
        2,
        qualified=["SPY", "NVDA"],
        code_exits=[{"ticker": "QQQ", "rule": "stop"}],
    )
    assert set(record) == {"at", "note", "trades_made"}
    stored = account.state()["last_session"]
    assert stored["qualified"] == ["SPY", "NVDA"]
    assert stored["code_exits"] == [{"ticker": "QQQ", "rule": "stop"}]
    assert account.snapshot({})["last_session"] == record


def test_deposit_clears_the_halt_and_rebases_the_peak(account: PaperAccount) -> None:
    account.deposit(100)
    account.set_halted()
    assert account.state()["halted"] is True
    account.deposit(50)
    state = account.state()
    assert state["halted"] is False
    assert state["peak_value"] == 150.0


def test_backfill_metadata_on_legacy_positions(tmp_path: Path) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "cash": 20.0,
                "deposits_total": 100.0,
                "positions": {"SPY": {"shares": 0.16, "avg_cost": 500.0, "last_price": 500.0}},
                "trades": [],
                "last_session": None,
            }
        )
    )
    account = PaperAccount(path)
    now = datetime(2026, 12, 14, 10, 30, tzinfo=ZoneInfo("America/New_York"))
    assert account.backfill_metadata(now) == ["SPY"]
    position = account.state()["positions"]["SPY"]
    assert position["entry_price"] == 500.0
    assert position["stop_price"] == 495.0
    assert position["risk_per_share"] == 5.0
    assert position["entry_at"] == now.isoformat()
    assert account.backfill_metadata(now) == []  # already stamped
