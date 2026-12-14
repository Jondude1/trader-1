"""Playbook v5: the four-seat panel — context, consensus, panel mode.

The panel convenes outside the service; these tests feed it canned
ballots through the same fakes as the v2-v4 session tests. The consensus
rules under test are the code's, not any seat's: 3 of 4 to act, every
seat present when fewer than four voted, a veto kills a buy, and the
code exits never wait for any of it.
"""

from __future__ import annotations

import pytest

from tests.test_paper import call, hold_chat, make_api
from tests.test_session import (
    NOW,
    SPY_QUALIFIED,
    FakeHermes,
    forbidden_chat,
    make_signal,
    quotes,
    quotes_at,
    reply,
    session,
    signals_from,
)
from trader.hermes import HermesClient
from trader.paper import PaperAccount
from trader.service import RequestError
from trader.session import (
    EMPTY_NOTE,
    STOP_REASON,
    guardian_check,
    panel_context,
    parse_panel_payload,
    run_panel_session,
    run_scheduled_slot,
)

# ------------------------------------------------------------------ ballots


def vote(seat, action, ticker=None, *, veto=None, confidence=0.8):
    return {
        "seat": seat,
        "action": action,
        "ticker": ticker,
        "confidence": confidence,
        "reason": f"{seat} speaks",
        "veto": veto,
    }


def pbuy(ticker, amount=50):
    return {"action": "buy", "ticker": ticker, "amount_usd": amount, "reason": "the pick"}


def psell(ticker):
    return {"action": "sell", "ticker": ticker, "shares": "all", "reason": "the exit"}


def ballot(votes, *decisions, note="The panel has spoken."):
    return parse_panel_payload(
        {"votes": votes, "decision": {"note": note, "decisions": list(decisions)}}
    )


def panel_session(account, payload, *, signals=None, now=NOW, quotes_fn=quotes):
    return run_panel_session(
        account,
        payload,
        quotes_fn=quotes_fn,
        signals_fn=signals_from(signals or {}),
        now=now,
    )


def unanimous_buy(ticker="SPY"):
    return [vote(seat, "buy", ticker) for seat in ("helios", "hermes", "claude", "google")]


# ------------------------------------------------------------- payload shape


def test_payload_validation_rejects_bad_ballots():
    with pytest.raises(RequestError, match="unknown seat"):
        ballot([vote("skynet", "buy", "SPY")], pbuy("SPY"))
    with pytest.raises(RequestError, match="names no ticker"):
        ballot([vote("helios", "buy")], pbuy("SPY"))
    with pytest.raises(RequestError, match="not usable"):
        ballot(unanimous_buy(), {"action": "buy", "ticker": "SPY", "reason": "no amount"})
    with pytest.raises(RequestError, match="JSON object"):
        parse_panel_payload(["not", "a", "dict"])


def test_payload_normalizes_votes():
    payload = ballot([vote("Helios", "buy", "spy")], pbuy("SPY"))
    (v,) = payload["votes"]
    assert v["seat"] == "helios" and v["ticker"] == "SPY" and v["veto"] is None


# ------------------------------------------------------------------ context


def test_context_previews_pending_exits_without_trading(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy(
        "SPY", 25, 500, "test setup", stop_price=495, entry_vwap=495, entry_at=NOW.isoformat()
    )
    before = account.state()
    ctx = panel_context(
        account,
        quotes_fn=quotes_at({"SPY": 494.0}),
        signals_fn=signals_from({"SPY": make_signal("SPY", 494.0, 493.0, rvol=0.5)}),
        now=NOW,
    )
    assert ctx["pending_code_exits"] == [{"ticker": "SPY", "rule": "stop"}]
    (position,) = ctx["positions"]
    assert position["ticker"] == "SPY" and position["stop_price"] == 495.0
    after = account.state()
    # The position is unsold and the cash untouched (a snapshot may
    # refresh the last-known price — that is all a read may do).
    assert after["positions"]["SPY"]["shares"] == before["positions"]["SPY"]["shares"]
    assert after["cash"] == before["cash"]
    assert after["last_session"] is None  # no session was recorded
    assert account.race_state() is None  # and the race was not started


def test_context_lists_qualified_candidates_and_no_pending_exits(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    ctx = panel_context(
        account,
        quotes_fn=quotes,
        signals_fn=signals_from(SPY_QUALIFIED),
        now=NOW,
    )
    assert [c["ticker"] for c in ctx["qualified_candidates"]] == ["SPY"]
    assert ctx["vetoed_candidates"] == []
    assert ctx["pending_code_exits"] == []
    assert ctx["risk"]["max_positions"] == 2


def test_context_endpoint_is_read_only(tmp_path):
    api = make_api(tmp_path, hold_chat)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 100})
    status, ctx = call(api, "GET", "/api/v1/paper/context")
    assert status == 200
    assert [c["ticker"] for c in ctx["qualified_candidates"]] == ["SPY"]
    assert ctx["pending_code_exits"] == [] and ctx["vetoed_candidates"] == []
    status, snap = call(api, "GET", "/api/v1/paper")
    assert snap["cash"] == 100.0 and snap["last_session"] is None


# --------------------------------------------------------------- panel acts


def test_panel_act_executes_a_consensus_buy_at_the_code_size(tmp_path):
    api = make_api(tmp_path, hold_chat)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 100})
    votes = [
        vote("helios", "buy", "SPY"),
        vote("hermes", "buy", "SPY"),
        vote("claude", "buy", "SPY"),
        vote("google", "hold"),
    ]
    status, out = call(
        api,
        "POST",
        "/api/v1/paper/panel-act",
        {
            "votes": votes,
            "decision": {"note": "Three seats want SPY.", "decisions": [pbuy("SPY", 50)]},
        },
    )
    assert status == 200
    (trade,) = out["session"]["executed"]
    # The panel picks; the code sizes — the 25% position cap binds at $25.
    assert trade["ticker"] == "SPY" and trade["amount"] == 25.0
    assert out["snapshot"]["cash"] == 75.0

    record = api.paper.state()["last_session"]
    panel = record["panel"]
    assert [v["seat"] for v in panel["votes"]] == ["helios", "hermes", "claude", "google"]
    assert panel["evaluated"] is True
    (outcome,) = panel["outcomes"]
    assert outcome == {
        "action": "buy",
        "ticker": "SPY",
        "accepted": True,
        "reason": "3 of 4 seats backed buying SPY (needed 3)",
    }
    # The app contract is untouched: the projection is still three keys.
    status, snap = call(api, "GET", "/api/v1/paper")
    assert set(snap["last_session"]) == {"at", "note", "trades_made"}


def test_two_of_four_is_not_a_consensus(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    votes = [
        vote("helios", "buy", "SPY"),
        vote("hermes", "buy", "SPY"),
        vote("claude", "hold"),
        vote("google", "none"),
    ]
    out = panel_session(account, ballot(votes, pbuy("SPY")), signals=SPY_QUALIFIED)
    assert out["executed"] == []
    assert out["note"].startswith("Panel decision rejected:")
    assert "only 2 of 4 seats backed buying SPY (needed 3)" in out["note"]
    (outcome,) = account.state()["last_session"]["panel"]["outcomes"]
    assert outcome["accepted"] is False


def test_a_veto_kills_a_buy_even_at_four_of_four(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    votes = unanimous_buy()
    votes[3]["veto"] = "SPY reports after the close — a coin flip, not momentum"
    out = panel_session(account, ballot(votes, pbuy("SPY")), signals=SPY_QUALIFIED)
    assert out["executed"] == []
    assert "SPY was vetoed by google" in out["note"]
    assert "SPY" not in account.state()["positions"]


def test_three_seats_present_must_agree_unanimously(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    three = [vote(seat, "buy", "SPY") for seat in ("helios", "hermes", "claude")]
    out = panel_session(account, ballot(three, pbuy("SPY")), signals=SPY_QUALIFIED)
    assert [t["ticker"] for t in out["executed"]] == ["SPY"]

    account2 = PaperAccount(tmp_path / "paper2.json")
    account2.deposit(100)
    split = [
        vote("helios", "buy", "SPY"),
        vote("hermes", "buy", "SPY"),
        vote("claude", "hold"),
    ]
    out = panel_session(account2, ballot(split, pbuy("SPY")), signals=SPY_QUALIFIED)
    assert out["executed"] == []
    assert "only 2 of 3 seats backed buying SPY (needed 3)" in out["note"]


def test_consensus_is_necessary_but_not_sufficient(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    # Four of four for NVDA — but only SPY passed the system's gates.
    out = panel_session(account, ballot(unanimous_buy("NVDA"), pbuy("NVDA")), signals=SPY_QUALIFIED)
    assert out["executed"] == []
    assert "not a qualified candidate" in out["note"]
    (outcome,) = account.state()["last_session"]["panel"]["outcomes"]
    assert outcome["accepted"] is True  # consensus held; the gates refused


def test_a_discretionary_sell_needs_consensus_but_a_code_exit_does_not(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy(
        "SPY", 25, 500, "test setup", stop_price=495, entry_vwap=495, entry_at=NOW.isoformat()
    )
    account.buy("QQQ", 25, 400, "test setup", stop_price=396, entry_at=NOW.isoformat())
    votes = [
        vote("helios", "sell", "QQQ"),
        vote("hermes", "hold"),
        vote("claude", "hold"),
        vote("google", "none"),
    ]
    out = panel_session(
        account,
        ballot(votes, psell("QQQ")),
        quotes_fn=quotes_at({"SPY": 494.0, "QQQ": 400.0}),
    )
    # The stop-loss fired on its own; the panel's QQQ sale did not.
    (trade,) = out["executed"]
    assert trade["ticker"] == "SPY" and trade["reason"] == STOP_REASON
    assert "QQQ" in account.state()["positions"]
    (outcome,) = account.state()["last_session"]["panel"]["outcomes"]
    assert outcome["accepted"] is False
    assert "only 1 of 4 seats backed selling QQQ" in outcome["reason"]


def test_panel_votes_are_stored_even_when_the_session_ends_early(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")  # empty: no session business
    out = panel_session(account, ballot(unanimous_buy(), pbuy("SPY")), signals=SPY_QUALIFIED)
    assert out["note"] == EMPTY_NOTE
    panel = account.state()["last_session"]["panel"]
    assert len(panel["votes"]) == 4
    assert panel["evaluated"] is False and panel["outcomes"] == []


def test_panel_act_rejects_a_malformed_body(tmp_path):
    api = make_api(tmp_path, hold_chat)
    status, err = call(api, "POST", "/api/v1/paper/panel-act", {"votes": "nope"})
    assert status == 400 and "votes list" in err["error"]


# --------------------------------------------------------------- panel mode


def test_panel_mode_endpoint_persists_the_flag(tmp_path):
    api = make_api(tmp_path, hold_chat)
    status, out = call(api, "POST", "/api/v1/paper/panel-mode", {"enabled": True})
    assert status == 200 and out == {"panel_mode": True}
    assert api.paper.panel_mode() is True
    # A fresh account object over the same file sees the same switch.
    assert PaperAccount(tmp_path / "state.json").panel_mode() is True
    status, _err = call(api, "POST", "/api/v1/paper/panel-mode", {"enabled": "yes"})
    assert status == 400
    status, out = call(api, "POST", "/api/v1/paper/panel-mode", {"enabled": False})
    assert out == {"panel_mode": False}


def test_panel_act_still_works_with_panel_mode_on(tmp_path):
    api = make_api(tmp_path, hold_chat)
    call(api, "POST", "/api/v1/paper/deposit", {"amount": 100})
    call(api, "POST", "/api/v1/paper/panel-mode", {"enabled": True})
    status, out = call(
        api,
        "POST",
        "/api/v1/paper/panel-act",
        {"votes": unanimous_buy(), "decision": {"note": "All in.", "decisions": [pbuy("SPY")]}},
    )
    assert status == 200
    assert [t["ticker"] for t in out["session"]["executed"]] == ["SPY"]


def test_scheduled_slot_with_panel_mode_off_is_a_v4_session(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    out = run_scheduled_slot(
        account,
        FakeHermes(
            reply({"action": "buy", "ticker": "SPY", "amount_usd": 50, "reason": "the setup"})
        ),
        quotes_fn=quotes,
        signals_fn=signals_from(SPY_QUALIFIED),
        now=NOW,
    )
    assert [t["ticker"] for t in out["executed"]] == ["SPY"]
    assert account.state()["last_session"]["note"] == "Acting on the plan."


def test_scheduled_slot_with_panel_mode_on_defers_the_real_book(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    # One ordinary session first, so the race (and the lab) has started
    # and the shadow holds the SPY it mechanically bought.
    session(account, FakeHermes(reply()), signals=SPY_QUALIFIED)
    real_before = account.state()
    shadow_before = account.shadow().state()
    assert "SPY" in shadow_before["positions"]

    account.set_panel_mode(True)
    # The slot's market has SPY under the shadow's stop: proof the
    # mechanical books still run is the shadow's stop exit filling.
    out = run_scheduled_slot(
        account,
        HermesClient(chat=forbidden_chat),  # Hermes must not be consulted
        quotes_fn=quotes_at({"SPY": 494.0}),
        signals_fn=signals_from({}),
        now=NOW,
    )
    assert "Panel mode is on" in out["note"]
    assert out["executed"] == []
    real_after = account.state()
    assert real_after["trades"] == real_before["trades"]  # the real book sat out
    assert real_after["last_session"] == real_before["last_session"]
    shadow_after = account.shadow().state()
    assert shadow_after["positions"] == {}  # its stop exit fired in the slot
    assert len(shadow_after["trades"]) == len(shadow_before["trades"]) + 1


def test_guardian_and_flatten_do_not_wait_for_the_panel(tmp_path):
    account = PaperAccount(tmp_path / "paper.json")
    account.deposit(100)
    account.buy(
        "SPY", 25, 500, "test setup", stop_price=495, entry_vwap=495, entry_at=NOW.isoformat()
    )
    account.set_panel_mode(True)
    trades = guardian_check(
        account,
        quotes_fn=quotes_at({"SPY": 494.0}),
        signals_fn=signals_from({"SPY": make_signal("SPY", 494.0, 493.0, rvol=0.5)}),
        now=NOW,
    )
    (trade,) = trades
    assert trade["reason"] == STOP_REASON
    assert account.state()["positions"] == {}
