"""Playbook v2 sessions for the paper account: code trades, Hermes ranks.

The research this follows (Alpha Arena, FINSABER, rta-bench, the Zarattini
noise-area work — see the repo's research notes) says free-form LLM trading
has no verified edge, while deterministic signals plus hard risk gates are
the structure that loses least and occasionally works. So a session here
runs in a fixed order, and most of it is not the model:

1. The account is valued and the day/peak risk counters rolled.
2. Positions opened before v2 are adopted with derived entry metadata.
3. Breakers first: a 20% peak drawdown halts trading until a deposit; at
   15:55 everything is flattened for the close.
4. Code exits fire for held positions — stop-loss, VWAP loss, +2R profit
   target, 90-minute time stop — each logged with a mechanical reason.
5. A -3% day flattens everything and ends the day's trading; -2% latches
   the no-new-buys breaker.
6. Deterministic signals (:mod:`trader.signals`) qualify at most a few
   candidates: above the noise band *and* VWAP, top-3 relative strength,
   RVOL ≥ 1, never before 10:00 ET.
7. Only then is Hermes asked — to rank or veto the qualified candidates
   and to judge the open positions. Its sizes are caps; code sizes every
   fill from a 1%-of-equity risk budget (0.5% once drawdown reaches 10%),
   with at most 2 positions, 25% of the account per position, 50%
   invested, and 3 new buys a day.

Sessions run every 30 minutes while the market is open — 9:30 to 16:00
Eastern, Monday to Friday, from ``trader paper loop``, which also runs the
15:55 flatten; the app can ask for a session right now. The schedule table
lives here so the loop and the API's ``next_session_at`` agree.

Playbook v3 adds four things on top of that shape. A **guardian** sweep
re-evaluates the code exits every five minutes while positions are open,
so a stop is never more than a few minutes stale between sessions. Every
fill pays **slippage** (5bp a side by default) — decisions are judged
against the quote, but the trade log records the worse price actually
paid. A ticker reporting **earnings today** is vetoed out of the
qualified list. And each session also runs a **shadow session**: a
signals-only twin account in the same state file that buys the top
qualified candidate under identical gates, sizing and exits, so Hermes's
judgment can be scored against the system alone (and both against SPY
buy-and-hold) over the 60-trading-day race in the paper scorecard.

Playbook v4 turns the shadow idea into an experiment lab. The trading
parameters now live in :mod:`trader.profiles`: the champion profile is
exactly the v2/v3 numbers and still drives the real account and the
shadow; four challenger profiles (``tight``, ``loose``, ``runner``,
``fast``) each run their own mechanical session in their own book after
every real session, sharing the session's one signal computation, and
the guardian and the flatten cover every book. Challengers never call
Hermes and never touch the real account — they exist so a better rule
set can prove itself over at least 20 race days before Jon promotes it.

Playbook v5 puts a four-seat panel over the real book, by Jon's standing
rule: Helios, Hermes, Claude and Google each vote independently — a
blind ballot, no seat seeing another's vote — and only a consensus may
trade. The panel itself is convened outside this service (a Helios
cycle); what lives here is the plumbing and the enforcement. The service
exposes the exact pre-decision context (:func:`panel_context`, including
the code exits that would fire), accepts a panel decision
(:func:`run_panel_session`), and verifies the consensus in code before
anything executes: a buy needs at least 3 of the 4 seats naming the same
ticker — or every seat present, when fewer than four votes arrive, so a
missing seat raises the bar instead of lowering it — and any seat's veto
of a ticker blocks its buy outright. Discretionary sells need the same
consensus; the code exits never wait for the panel and fire first,
exactly as they do before Hermes. Every gate after the consensus
(qualification, sizing, caps, breakers) still applies: consensus is
necessary, never sufficient. While ``panel_mode`` is on, the loop stops
running automatic real-book sessions and leaves them to the panel; the
guardian, the flatten and the mechanical books carry on unchanged.

Playbook v6 adds the crypto challenger (see :mod:`trader.paper`): one
more book trading BTC, ETH and six altcoins around the clock under
:func:`run_crypto_session` — the champion gates and sizing on crypto
signals, its own breakers, and no end-of-day flatten, because the
market never closes. Its fills pay per-tier slippage instead of the
equity 5bp, and the altcoins run Jon's tight exit rules: a hard stop
6% under entry and a trailing stop 4% under the position's peak,
checked by the same guardian cadence — now around the clock while a
crypto position is open.
"""

from __future__ import annotations

import json
import re
import time as time_module
from collections.abc import Callable, Mapping
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from trader.hermes import HermesClient, HermesError, parse_reply
from trader.paper import (
    WATCHLIST,
    PaperAccount,
    fill_price,
    get_quote_details,
    now_et,
    prices_from_details,
)
from trader.profiles import CHALLENGERS, CHAMPION, Profile
from trader.service import RequestError
from trader.signals import (
    CRYPTO_MAJORS,
    CRYPTO_UNIVERSE,
    build_crypto_signals,
    build_signals,
    crypto_qualified_candidates,
    qualified_candidates,
    vetoed_candidates,
)

ET = ZoneInfo("America/New_York")


def _session_times() -> tuple[tuple[int, int], ...]:
    """Every 30 minutes from the 9:30 open to the 16:00 close, inclusive."""
    slots = []
    minutes = 9 * 60 + 30
    while minutes <= 16 * 60:
        slots.append((minutes // 60, minutes % 60))
        minutes += 30
    return tuple(slots)


#: When sessions run: every half hour while the market is open.
SESSION_TIMES = _session_times()

#: The most trades one session may execute for Hermes, however much it asks.
MAX_SESSION_TRADES = 5

# -- the Playbook v2 risk numbers (research notes, section 5) ----------------
# The per-profile numbers (risk budget, profit target, time stop, entry
# gates) live in trader.profiles since Playbook v4; what remains here is
# shared by every profile: the breakers and the position caps.

#: The drawdown from the peak at which the risk budget halves.
HALVE_DRAWDOWN = 0.10
#: Drawdown from the all-time peak that halts trading until a deposit.
HALT_DRAWDOWN = 0.20
#: No position may exceed this share of the account; no more than this
#: share of the account may be invested at once.
MAX_POSITION_FRACTION = 0.25
MAX_INVESTED_FRACTION = 0.50
#: At most this many positions at once, and this many new buys per day.
MAX_POSITIONS = 2
MAX_BUYS_PER_DAY = 3
#: The day's P/L lines: -2% blocks new buys, -3% flattens everything.
DAY_BLOCK_BUYS_PNL = -0.02
DAY_FLATTEN_PNL = -0.03
#: Everything is sold at this time, every day — no overnight holds.
FLATTEN_TIME = time(15, 55)

#: How often the guardian re-checks the code exits while positions are open.
GUARDIAN_INTERVAL = timedelta(minutes=5)

EMPTY_NOTE = "Account is empty — add fake money in the app to give Hermes something to work with."
HALT_NOTE = "Trading is halted after a 20% drawdown — add fake money in the app to restart."
DAY_DONE_NOTE = (
    "The trading day is done — the system flattened the account at the close, "
    "and no new trades will open today."
)
DAILY_LOSS_NOTE = (
    "The account is down 3% on the day, so the system flattened everything "
    "and stopped trading for the day."
)
NO_CANDIDATES_NOTE = (
    "No ticker passed the system's entry gates this session, so nothing was bought."
)

STOP_REASON = "Sold by the system's stop-loss rule"
VWAP_REASON = "Sold by the system's VWAP rule"
TARGET_REASON = "Sold by the system's profit target"
TIME_REASON = "Sold by the system's 90-minute time stop"
FLATTEN_REASON = "Sold by the system's end-of-day flatten rule"
DAILY_LOSS_REASON = "Sold by the system's daily-loss flatten rule"

# -- the Playbook v6 crypto tiers ---------------------------------------------
# Jon's order: altcoins "can shoot up quickly", so they get tight rules —
# the moment one starts sliding, the system is out. Majors keep the
# champion exits; only their fills cost more than an equity's.

#: Slippage per side on the crypto majors (BTC, ETH).
CRYPTO_MAJOR_SLIPPAGE_BPS = 50.0
#: Slippage per side on the altcoins — thinner books, wider spreads.
CRYPTO_ALT_SLIPPAGE_BPS = 150.0
#: An altcoin is sold outright at this fraction of its entry price.
ALT_HARD_STOP_FRACTION = 0.94
#: An altcoin is sold once it slides to this fraction of its peak price.
ALT_TRAIL_FRACTION = 0.96
#: An altcoin that has not reached +1R within this many minutes is sold.
ALT_TIME_STOP_MIN = 60

ALT_STOP_REASON = "Sold by the system's altcoin hard stop"
ALT_TRAIL_REASON = "Sold by the system's altcoin trailing stop"
ALT_VWAP_REASON = "Sold by the system's altcoin VWAP rule"
ALT_TARGET_REASON = "Sold by the system's altcoin profit target"
ALT_TIME_REASON = "Sold by the system's altcoin 60-minute time stop"

_RULE_LABELS = {
    "stop": "the stop-loss rule",
    "vwap": "the VWAP rule",
    "target": "the profit target",
    "time": "the 90-minute time stop",
    "flatten": "the end-of-day flatten rule",
    "daily_loss": "the daily-loss flatten rule",
    "alt_stop": "the altcoin hard stop",
    "alt_trailing": "the altcoin trailing stop",
    "alt_vwap": "the altcoin VWAP rule",
    "alt_target": "the altcoin profit target",
    "alt_time": "the altcoin 60-minute time stop",
}

#: An injected signal builder for tests: (tickers, now) -> signal snapshots.
SignalsFn = Callable[[list[str], datetime], Mapping[str, Mapping[str, Any]]]

#: How one fill is priced: (action, ticker, quote) -> the price paid.
FillFn = Callable[[str, str, float], float]


def crypto_slippage_bps(ticker: str) -> float:
    """The per-side slippage for a crypto ticker: 50bp majors, 150bp alts."""
    return CRYPTO_MAJOR_SLIPPAGE_BPS if ticker in CRYPTO_MAJORS else CRYPTO_ALT_SLIPPAGE_BPS


def _equity_fill(action: str, ticker: str, quote: float) -> float:
    """An equity fill: the flat configured cost, whatever the ticker."""
    return fill_price(action, quote)


def _crypto_fill(action: str, ticker: str, quote: float) -> float:
    """A crypto fill: the ticker's tier cost (see :func:`crypto_slippage_bps`)."""
    return fill_price(action, quote, crypto_slippage_bps(ticker))


def next_session_after(now: datetime) -> datetime:
    """The next scheduled session start strictly after ``now`` (Eastern)."""
    now = now.astimezone(ET)
    for days in range(8):
        day = now + timedelta(days=days)
        if day.weekday() >= 5:
            continue
        for hour, minute in SESSION_TIMES:
            slot = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if slot > now:
                return slot
    raise AssertionError("no weekday slot within a week")  # pragma: no cover


def market_open(now: datetime) -> bool:
    """True during regular NYSE hours, 9:30-16:00 Eastern on a weekday."""
    now = now.astimezone(ET)
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 9 * 60 + 30 <= minutes < 16 * 60


def _risk_view(state: Mapping[str, Any], total_value: float) -> dict[str, Any]:
    """The day's P/L and the peak drawdown, from the rolled risk counters."""
    risk = state["risk"]
    start = risk.get("day_start_value")
    day_pnl = (total_value - float(start)) / float(start) if start else 0.0
    peak = state.get("peak_value")
    drawdown = (float(peak) - total_value) / float(peak) if peak else 0.0
    return {
        "day_pnl_pct": day_pnl,
        "drawdown_pct": max(0.0, drawdown),
        "buys_today": int(risk.get("buys_today", 0)),
        "buys_blocked": bool(risk.get("buys_blocked")),
        "stopped_out": list(risk.get("stopped_out", [])),
        "halted": bool(state.get("halted")),
    }


def _held_minutes(pos: Mapping[str, Any], now: datetime) -> float:
    """Minutes since the position's entry stamp; 0 when it cannot be read."""
    try:
        entry_at = datetime.fromisoformat(str(pos["entry_at"]))
    except (KeyError, ValueError):
        return 0.0
    return (now.astimezone(ET) - entry_at.astimezone(ET)).total_seconds() / 60.0


def _intraday(detail: Mapping[str, Any] | None) -> dict[str, Any]:
    """The day-trader fields from one quote detail; None when not live."""
    detail = detail or {}
    return {
        "change_pct": detail.get("change_pct"),
        "day_open": detail.get("day_open"),
        "day_high": detail.get("day_high"),
        "day_low": detail.get("day_low"),
        "range_pos": detail.get("range_pos"),
    }


def _candidate_view(c: Mapping[str, Any]) -> dict[str, Any]:
    """One qualified (or vetoed) candidate as the context presents it."""
    return {
        "ticker": c["ticker"],
        "price": c["price"],
        "vwap": c["vwap"],
        "band_pct": c["band_pct"],
        "ret_from_open": c["ret_from_open"],
        "rs": c["rs"],
        "rs_rank": c["rs_rank"],
        "rvol": c["rvol"],
    }


def build_context(
    state: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    details: Mapping[str, Mapping[str, Any]],
    now: datetime,
    *,
    candidates: list[dict[str, Any]] | None = None,
    risk: Mapping[str, Any] | None = None,
    raw_positions: Mapping[str, Mapping[str, Any]] | None = None,
    signals: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """What Hermes sees: the account, its R stats, the qualified few, the risk."""
    positions = []
    for p in snapshot["positions"]:
        entry: dict[str, Any] = {
            "ticker": p["ticker"],
            "shares": p["shares"],
            "avg_cost": p["avg_cost"],
            "price": p["price"],
            "pnl_pct": p["pnl_pct"],
            **_intraday(details.get(p["ticker"])),
            "vwap": (signals or {}).get(p["ticker"], {}).get("vwap"),
        }
        raw = (raw_positions or {}).get(p["ticker"], {})
        if raw.get("entry_price") is not None and raw.get("risk_per_share"):
            entry_price = float(raw["entry_price"])
            risk_per_share = float(raw["risk_per_share"])
            entry.update(
                entry_price=entry_price,
                stop_price=float(raw["stop_price"]),
                risk_per_share=risk_per_share,
                r_multiple=round((float(p["price"]) - entry_price) / risk_per_share, 4),
                held_minutes=int(_held_minutes(raw, now)),
            )
        else:  # pragma: no cover - backfill runs before this in a session
            entry.update(
                entry_price=None,
                stop_price=None,
                risk_per_share=None,
                r_multiple=None,
                held_minutes=None,
            )
        positions.append(entry)
    watchlist = {
        t: {
            "price": details[t]["price"],
            **_intraday(details[t]),
        }
        for t in WATCHLIST
        if t in details
    }
    recent = [dict(t) for t in reversed(state["trades"][-10:])]
    return {
        "now": now.astimezone(ET).isoformat(timespec="seconds"),
        "market_open": market_open(now),
        "cash": snapshot["cash"],
        "deposits_total": snapshot["deposits_total"],
        "positions": positions,
        "watchlist": watchlist,
        "recent_trades": recent,
        "qualified_candidates": [_candidate_view(c) for c in (candidates or [])],
        "risk": (
            {
                "day_pnl_pct": round(float(risk["day_pnl_pct"]), 4),
                "peak_drawdown_pct": round(float(risk["drawdown_pct"]), 4),
                "buys_today": risk["buys_today"],
                "buys_blocked": risk["buys_blocked"],
                "max_positions": MAX_POSITIONS,
                "max_buys_per_day": MAX_BUYS_PER_DAY,
            }
            if risk is not None
            else None
        ),
    }


def _exit_records(exits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"ticker": e["ticker"], "rule": e["rule"]} for e in exits]


def _exits_summary(exits: list[dict[str, Any]]) -> str:
    parts = [f"{e['ticker']} sold by {_RULE_LABELS[e['rule']]}" for e in exits]
    return "System exits first: " + "; ".join(parts) + "."


def flatten_positions(
    account: PaperAccount,
    quotes: Mapping[str, float],
    *,
    reason: str = FLATTEN_REASON,
    rule: str = "flatten",
    stop_out: bool = False,
    mark_day_done: bool = False,
    fill_fn: FillFn | None = None,
) -> list[dict[str, Any]]:
    """Sell everything held at ``quotes``; returns the exit records.

    This is code, not a decision: the 15:55 close-out, the -3% daily-loss
    flatten and the ``trader paper flatten`` command all land here.
    ``fill_fn`` prices the fills (the crypto book passes its per-tier
    pricer); the default is the equity fill.
    """
    fill = fill_fn if fill_fn is not None else _equity_fill
    exits: list[dict[str, Any]] = []
    for ticker in account.held_tickers():
        price = quotes.get(ticker)
        if price is None:
            continue
        try:
            trade = account.sell(ticker, "all", fill("sell", ticker, price), reason)
        except RequestError:  # pragma: no cover - held a moment ago
            continue
        if stop_out:
            account.note_stop_out(ticker)
        exits.append({"ticker": ticker, "rule": rule, "trade": trade})
    if mark_day_done:
        account.mark_flattened()
    return exits


def _exit_decision(
    ticker: str,
    pos: Mapping[str, Any],
    price: float | None,
    signals: Mapping[str, Mapping[str, Any]],
    now: datetime,
    profile: Profile,
) -> tuple[str | None, str | None, float] | None:
    """One position's exit evaluation: (rule, reason, effective stop).

    ``rule`` and ``reason`` are None when no exit has been earned; the
    third element is always the stop the position is judged against —
    for a trailing profile, the ratcheted one, computed here but never
    written by this function, so the caller can persist a ratchet even
    on a sweep that sells nothing. Returns None only when the position
    lacks the metadata (or the price) to judge it at all. The rules, in
    order: the hard stop, the VWAP loss (entered above VWAP, now below
    it), the profit target (+2R for the champion), and the time stop
    for a trade that has not reached +1R within the profile's minutes.
    This one evaluation is shared by the executing sweeps
    (:func:`_code_exits`) and by the panel context's read-only preview
    (:func:`_pending_exits`), so what the panel is told would fire is
    exactly what a session would do.
    """
    entry, stop, rps = pos.get("entry_price"), pos.get("stop_price"), pos.get("risk_per_share")
    if entry is None or stop is None or rps is None or price is None:
        return None
    entry, stop, rps = float(entry), float(stop), float(rps)
    if profile.trailing:
        if price >= entry + 2 * rps:
            stop = max(stop, entry + rps)
        elif price >= entry + rps:
            stop = max(stop, entry)
    if price <= stop:
        return "stop", STOP_REASON, stop
    vwap_now = signals.get(ticker, {}).get("vwap")
    entry_vwap = pos.get("entry_vwap")
    if (
        entry_vwap is not None
        and entry > float(entry_vwap)
        and vwap_now is not None
        and price < float(vwap_now)
    ):
        return "vwap", VWAP_REASON, stop
    if not profile.trailing and price >= entry + profile.target_r * rps:
        return "target", TARGET_REASON, stop
    if _held_minutes(pos, now) >= profile.time_stop_min and price - entry < rps:
        return "time", f"Sold by the system's {profile.time_stop_min}-minute time stop", stop
    return None, None, stop


def _code_exits(
    account: PaperAccount,
    signals: Mapping[str, Mapping[str, Any]],
    quotes: Mapping[str, float],
    now: datetime,
    profile: Profile = CHAMPION,
    fill_fn: FillFn | None = None,
) -> list[dict[str, Any]]:
    """The mechanical exits, evaluated for every position before Hermes.

    The rules themselves live in :func:`_exit_decision`; this is the
    executing half — a trailing profile's ratcheted stop is written
    back to the book first (so it never moves down and every later
    sweep judges against the same number), then the position is sold
    at the slipped price. A stop-loss exit also bans the ticker for
    the rest of the day. Shared by full sessions and by the guardian's
    five-minute sweeps (Playbook v3). ``fill_fn`` prices the fills; the
    default is the equity fill.
    """
    fill = fill_fn if fill_fn is not None else _equity_fill
    exits: list[dict[str, Any]] = []
    for ticker, pos in sorted(account.positions_detail().items()):
        price = quotes.get(ticker)
        evaluation = _exit_decision(ticker, pos, price, signals, now, profile)
        if evaluation is None or price is None:
            continue
        rule, reason, stop = evaluation
        if profile.trailing and stop > float(pos["stop_price"]):
            account.update_stop(ticker, stop)
        if rule is None or reason is None:
            continue
        try:
            trade = account.sell(ticker, "all", fill("sell", ticker, price), reason)
        except RequestError:  # pragma: no cover - held a moment ago
            continue
        if rule == "stop":
            account.note_stop_out(ticker)
        exits.append({"ticker": ticker, "rule": rule, "trade": trade})
    return exits


def _pending_exits(
    account: PaperAccount,
    signals: Mapping[str, Mapping[str, Any]],
    quotes: Mapping[str, float],
    now: datetime,
    profile: Profile = CHAMPION,
) -> list[dict[str, Any]]:
    """The code exits that would fire if a session ran now — read-only.

    The same :func:`_exit_decision` evaluation as the executing sweep,
    with nothing sold, no ratchet written and nothing recorded: the
    preview the panel context hands the four seats (Playbook v5), so
    they vote knowing what the system is about to do anyway.
    """
    out: list[dict[str, Any]] = []
    for ticker, pos in sorted(account.positions_detail().items()):
        evaluation = _exit_decision(ticker, pos, quotes.get(ticker), signals, now, profile)
        if evaluation is not None and evaluation[0] is not None:
            out.append({"ticker": ticker, "rule": evaluation[0]})
    return out


# -- the Playbook v5 panel ----------------------------------------------------
#
# Jon's standing rule: every real-book decision is run through four minds
# — Helios, Hermes, Claude, Google — each voting independently (a blind
# ballot), then a consensus. The panel convenes outside this service; the
# code here validates what it sends, verifies the consensus against the
# votes, and only then lets the ordinary pipeline execute it.

#: The four seats, by the names the panel cycle uses for them.
PANEL_SEATS = ("helios", "hermes", "claude", "google")

#: The actions a seat may vote for (a decision uses Hermes's buy/sell/hold).
PANEL_VOTE_ACTIONS = ("buy", "sell", "hold", "none")


def parse_panel_payload(data: Any) -> dict[str, Any]:
    """Validate one panel-act body into ``{votes, decision}``.

    The decision is held to exactly the standard a Hermes reply is held
    to (it is parsed by :func:`trader.hermes.parse_reply`); the votes
    are normalized — seats and tickers cased, missing optional fields
    defaulted — so what the session record stores is the canonical
    ballot. Anything malformed raises :class:`RequestError`.
    """
    if not isinstance(data, dict):
        raise RequestError("the panel request body must be a JSON object")
    raw_votes = data.get("votes")
    if not isinstance(raw_votes, list):
        raise RequestError("the panel request has no votes list")
    votes = [_validate_vote(v) for v in raw_votes]
    raw_decision = data.get("decision")
    if not isinstance(raw_decision, dict):
        raise RequestError("the panel request has no decision object")
    try:
        decision = parse_reply(json.dumps(raw_decision))
    except HermesError as exc:
        raise RequestError(f"the panel decision is not usable ({exc})") from exc
    return {"votes": votes, "decision": decision}


def _validate_vote(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise RequestError("a panel vote was not an object")
    seat = item.get("seat")
    if not isinstance(seat, str) or seat.strip().lower() not in PANEL_SEATS:
        raise RequestError(f"a panel vote has an unknown seat {seat!r}")
    action = item.get("action")
    if action not in PANEL_VOTE_ACTIONS:
        raise RequestError(f"a panel vote has an unknown action {action!r}")
    ticker = item.get("ticker")
    if ticker is not None:
        if not isinstance(ticker, str) or not ticker.strip():
            raise RequestError("a panel vote's ticker was not text")
        ticker = ticker.strip().upper()
    if action in ("buy", "sell") and ticker is None:
        raise RequestError(f"a {action} vote names no ticker")
    confidence = item.get("confidence", 0.0)
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise RequestError("a panel vote's confidence was not a number")
    reason = item.get("reason", "")
    if not isinstance(reason, str):
        raise RequestError("a panel vote's reason was not text")
    veto = item.get("veto")
    if veto is not None and not isinstance(veto, str):
        raise RequestError("a panel vote's veto was not text")
    return {
        "seat": seat.strip().lower(),
        "action": action,
        "ticker": ticker,
        "confidence": float(confidence),
        "reason": reason,
        "veto": veto,
    }


def _supporting_seats(votes: list[Mapping[str, Any]], action: str, ticker: str) -> set[str]:
    """The distinct seats that voted ``action`` on ``ticker``."""
    return {str(v["seat"]) for v in votes if v["action"] == action and v.get("ticker") == ticker}


def _vetoing_seats(votes: list[Mapping[str, Any]], ticker: str) -> list[str]:
    """The seats whose veto names ``ticker`` (as a word in the veto text)."""
    pattern = re.compile(rf"\b{re.escape(ticker)}\b")
    return [
        str(v["seat"])
        for v in votes
        if isinstance(v.get("veto"), str) and pattern.search(str(v["veto"]).upper())
    ]


def _verify_consensus(
    votes: list[Mapping[str, Any]],
    decisions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Check a panel decision against its votes; return (accepted, outcomes).

    The bar, in code, not in any seat's say-so: a buy or a discretionary
    sell needs the backing of at least 3 of the 4 seats — and when fewer
    than four seats voted, of *every* seat that did, so a missing seat
    raises the bar rather than lowering it. A veto naming the ticker
    kills a buy however the rest voted. Holds need nothing. Every
    decision gets an outcome — accepted or rejected, and why — for the
    session record.
    """
    present = {str(v["seat"]) for v in votes}
    required = 3 if len(present) >= len(PANEL_SEATS) else len(present)
    accepted: list[dict[str, Any]] = []
    outcomes: list[dict[str, Any]] = []
    for d in decisions:
        action, ticker = d["action"], d["ticker"]
        ok, why = True, "holds need no consensus"
        if action in ("buy", "sell"):
            verb = "buying" if action == "buy" else "selling"
            vetoes = _vetoing_seats(votes, ticker) if action == "buy" else []
            support = _supporting_seats(votes, action, ticker)
            if vetoes:
                ok = False
                why = f"{ticker} was vetoed by {', '.join(vetoes)}"
            elif not present:
                ok = False
                why = f"no panel votes were cast to back {verb} {ticker}"
            elif len(support) >= required:
                why = (
                    f"{len(support)} of {len(present)} seats backed {verb} "
                    f"{ticker} (needed {required})"
                )
            else:
                ok = False
                why = (
                    f"only {len(support)} of {len(present)} seats backed "
                    f"{verb} {ticker} (needed {required})"
                )
        outcomes.append({"action": action, "ticker": ticker, "accepted": ok, "reason": why})
        if ok:
            accepted.append(d)
    return accepted, outcomes


def panel_context(
    account: PaperAccount,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The pre-decision context for the panel, read-only (Playbook v5).

    Exactly what a real-book session would put in front of Hermes right
    now — the :func:`build_context` payload — plus the candidates the
    earnings veto blocked and ``pending_code_exits``: the code exits
    that would fire if a session ran now, computed by
    :func:`_pending_exits` without executing anything. Reading the
    snapshot may refresh last-known prices and roll the day counters,
    as any snapshot does; nothing here trades, records a session, or
    starts the race.
    """
    now = now or now_et()
    state = account.state()
    tickers = list(dict.fromkeys([*WATCHLIST, *sorted(state["positions"])]))
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    snapshot = account.snapshot(quotes)
    risk = _risk_view(account.state(), float(snapshot["total_value"]))
    signals = signals_fn(tickers, now) if signals_fn is not None else build_signals(tickers, now)
    context = build_context(
        account.state(),
        snapshot,
        details,
        now,
        candidates=qualified_candidates(signals, now),
        risk=risk,
        raw_positions=account.positions_detail(),
        signals=signals,
    )
    context["vetoed_candidates"] = [_candidate_view(c) for c in vetoed_candidates(signals, now)]
    context["pending_code_exits"] = _pending_exits(account, signals, quotes, now)
    return context


def _run_real_session(
    account: PaperAccount,
    hermes: HermesClient | None = None,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
    panel: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one Playbook v2 session on the real account (see :func:`run_session`).

    With ``panel`` (a validated Playbook v5 payload, see
    :func:`parse_panel_payload`), the panel's decision stands in for
    the Hermes call — after :func:`_verify_consensus` has checked it
    against the seats' votes in code. Everything before that point is
    identical either way: the day roll, the backfill, the breakers and
    the code exits never wait for any mind, silicon or otherwise.
    """
    now = now or now_et()
    at = now.astimezone(ET).isoformat(timespec="seconds")
    panel_votes: list[Mapping[str, Any]] = list(panel["votes"]) if panel is not None else []
    panel_outcomes: list[dict[str, Any]] = []
    panel_evaluated = False
    state = account.state()
    tickers = list(dict.fromkeys([*WATCHLIST, *sorted(state["positions"])]))
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    snapshot = account.snapshot(quotes)  # also rolls the day / peak counters
    risk = _risk_view(account.state(), float(snapshot["total_value"]))
    # The first v3 run starts the three-way race from this valuation.
    account.ensure_race(float(snapshot["total_value"]), quotes.get("SPY"), now)
    # The first v4 run seeds the challenger books from the same line.
    account.ensure_variants(float(snapshot["total_value"]), now)

    notes: list[str] = []
    backfilled = account.backfill_metadata(now)
    if backfilled:
        notes.append(f"Picked up existing positions under the new rules: {', '.join(backfilled)}.")

    def finish(
        note: str,
        executed: list[dict[str, Any]],
        *,
        qualified: list[str] | None = None,
        vetoed: list[str] | None = None,
        code_exits: list[dict[str, Any]] | None = None,
        decisions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        full = " ".join(part for part in [*notes, note] if part)
        account.record_session(
            full,
            len(executed),
            qualified=qualified or [],
            vetoed=vetoed or [],
            code_exits=_exit_records(code_exits or []),
            panel=(
                {
                    "votes": panel_votes,
                    "outcomes": panel_outcomes,
                    "evaluated": panel_evaluated,
                }
                if panel is not None
                else None
            ),
        )
        account.note_race_day(now)
        return {"at": at, "note": full, "decisions": decisions or [], "executed": executed}

    # The drawdown halt: nothing trades until fresh fake money restarts it.
    if risk["halted"] or risk["drawdown_pct"] >= HALT_DRAWDOWN:
        if not risk["halted"]:
            account.set_halted()
        return finish(HALT_NOTE, [])

    # Past the close, a session is just the flatten reporting the day done.
    if now.weekday() < 5 and now.astimezone(ET).time() >= FLATTEN_TIME:
        exits = flatten_positions(account, quotes, mark_day_done=True)
        return finish(DAY_DONE_NOTE, [e["trade"] for e in exits], code_exits=exits)

    if snapshot["cash"] <= 0 and not snapshot["positions"]:
        return finish(EMPTY_NOTE, [])

    signals = signals_fn(tickers, now) if signals_fn is not None else build_signals(tickers, now)

    # The -3% day breaker: flatten everything, end the day's trading.
    if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL:
        exits = flatten_positions(
            account, quotes, reason=DAILY_LOSS_REASON, rule="daily_loss", stop_out=True
        )
        account.block_buys_today()
        return finish(DAILY_LOSS_NOTE, [e["trade"] for e in exits], code_exits=exits)

    # Code exits run before Hermes is asked anything.
    exits = _code_exits(account, signals, quotes, now)
    if exits:
        snapshot = account.snapshot(quotes)
        risk = _risk_view(account.state(), float(snapshot["total_value"]))
        if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL and snapshot["positions"]:
            more = flatten_positions(
                account, quotes, reason=DAILY_LOSS_REASON, rule="daily_loss", stop_out=True
            )
            exits += more
            account.block_buys_today()
            return finish(DAILY_LOSS_NOTE, [e["trade"] for e in exits], code_exits=exits)
    if risk["day_pnl_pct"] <= DAY_BLOCK_BUYS_PNL and not risk["buys_blocked"]:
        account.block_buys_today()
        risk = {**risk, "buys_blocked": True}
        notes.append(
            "The account is down 2% or more on the day, so the daily loss "
            "limit blocks new buys for the rest of today."
        )

    candidates = qualified_candidates(signals, now)
    qualified = [c["ticker"] for c in candidates]
    vetoed = [c["ticker"] for c in vetoed_candidates(signals, now)]
    if not candidates and not snapshot["positions"]:
        return finish(
            NO_CANDIDATES_NOTE, [e["trade"] for e in exits], code_exits=exits, vetoed=vetoed
        )

    context = build_context(
        account.state(),
        snapshot,
        details,
        now,
        candidates=candidates,
        risk=risk,
        raw_positions=account.positions_detail(),
        signals=signals,
    )
    consensus_skips: list[str] = []
    if panel is not None:
        # The panel's decision stands in for the Hermes call — but only
        # the parts of it the votes actually back, verified here in code.
        accepted, outcomes = _verify_consensus(panel_votes, panel["decision"]["decisions"])
        panel_outcomes = outcomes
        panel_evaluated = True
        actionable = [o for o in outcomes if o["action"] in ("buy", "sell")]
        rejected = [o for o in actionable if not o["accepted"]]
        consensus_skips = [str(o["reason"]) for o in rejected]
        note = str(panel["decision"]["note"])
        if actionable and len(rejected) == len(actionable):
            # The whole decision died on consensus: the note leads with
            # that, and the reasons are not repeated in the Skipped tail.
            note = f"Panel decision rejected: {'; '.join(consensus_skips)}."
            consensus_skips = []
        reply: dict[str, Any] = {"note": note, "decisions": accepted}
    else:
        client = hermes or HermesClient()
        try:
            reply = client.decide(context)
        except HermesError as exc:
            note = f"Hermes couldn't be reached this session, so nothing new was traded. ({exc})"
            return finish(
                note,
                [e["trade"] for e in exits],
                qualified=qualified,
                vetoed=vetoed,
                code_exits=exits,
            )

    candidate_map = {c["ticker"]: c for c in candidates}
    executed, skipped = _execute(
        account, reply["decisions"], quotes, snapshot, candidate_map, risk, now
    )
    skipped = consensus_skips + skipped
    if exits:
        notes.append(_exits_summary(exits))
    note = reply["note"]
    if skipped:
        note = f"{note} Skipped: {'; '.join(skipped)}."
    return finish(
        note,
        [e["trade"] for e in exits] + executed,
        qualified=qualified,
        vetoed=vetoed,
        code_exits=exits,
        decisions=reply["decisions"],
    )


def run_session(
    account: PaperAccount,
    hermes: HermesClient | None = None,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one full session; returns ``{at, note, decisions, executed}``.

    ``decisions`` is Hermes's parsed reply (empty when it was not asked or
    failed); ``executed`` is every trade that filled on the real account,
    code exits first. The signals-only shadow session runs right after,
    on the same market; its trades land in the shadow book, never here.
    """
    now = now or now_et()
    result = _run_real_session(account, hermes, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)
    run_shadow_session(account, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)
    run_variant_sessions(account, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)
    return result


def run_panel_session(
    account: PaperAccount,
    panel: Mapping[str, Any],
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one four-seat panel session on the real account (Playbook v5).

    ``panel`` is a validated payload (see :func:`parse_panel_payload`):
    the seats' blind votes and the consensus decision they produced.
    The session is the ordinary pipeline — day roll, backfill, code
    exits first, breakers, qualification — with the panel's decision in
    place of the Hermes call and the consensus verified in code before
    anything executes; the votes and the per-decision outcomes are
    stored in the session record. The shadow and challenger sessions
    run after, exactly as for a Hermes session: the controls never
    panel. Returns ``{at, note, decisions, executed}`` with only the
    consensus-accepted decisions in ``decisions``.
    """
    now = now or now_et()
    result = _run_real_session(
        account, None, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now, panel=panel
    )
    run_shadow_session(account, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)
    run_variant_sessions(account, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)
    return result


def _run_mechanical_session(
    book: PaperAccount,
    profile: Profile,
    *,
    label: str,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    signals: Mapping[str, Mapping[str, Any]] | None = None,
    now: datetime,
) -> dict[str, Any]:
    """One mechanical session on one book under one profile.

    Same valuation, same breakers, same code exits, same gates and sizing
    as the real session — but the only "decision" is mechanical: buy the
    top-ranked candidate that qualifies under *this profile's* gates.
    Hermes is never consulted. ``signals`` may carry a computation the
    caller already made (the challengers share one per session round);
    without it the signals are built here, as the shadow has always done.
    """
    state = book.state()
    tickers = list(dict.fromkeys([*WATCHLIST, *sorted(state["positions"])]))
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    snapshot = book.snapshot(quotes)
    risk = _risk_view(book.state(), float(snapshot["total_value"]))

    def done(
        note: str, trades: list[dict[str, Any]], exits: list[dict[str, Any]]
    ) -> dict[str, Any]:
        book.record_session(
            note,
            len(trades),
            qualified=[c["ticker"] for c in qualified_candidates(signals_map, now, profile)],
            vetoed=[c["ticker"] for c in vetoed_candidates(signals_map, now, profile)],
            code_exits=_exit_records(exits),
        )
        return {"trades": trades}

    if risk["halted"] or risk["drawdown_pct"] >= HALT_DRAWDOWN:
        if not risk["halted"]:
            book.set_halted()
        return {"trades": []}
    if now.weekday() < 5 and now.astimezone(ET).time() >= FLATTEN_TIME:
        exits = flatten_positions(book, quotes, mark_day_done=True)
        return {"trades": [e["trade"] for e in exits]}
    if snapshot["cash"] <= 0 and not snapshot["positions"]:
        return {"trades": []}

    signals_map: Mapping[str, Mapping[str, Any]] = (
        signals
        if signals is not None
        else (signals_fn(tickers, now) if signals_fn is not None else build_signals(tickers, now))
    )

    if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL:
        exits = flatten_positions(
            book, quotes, reason=DAILY_LOSS_REASON, rule="daily_loss", stop_out=True
        )
        book.block_buys_today()
        return done(DAILY_LOSS_NOTE, [e["trade"] for e in exits], exits)

    exits = _code_exits(book, signals_map, quotes, now, profile)
    if exits:
        snapshot = book.snapshot(quotes)
        risk = _risk_view(book.state(), float(snapshot["total_value"]))
        if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL and snapshot["positions"]:
            more = flatten_positions(
                book, quotes, reason=DAILY_LOSS_REASON, rule="daily_loss", stop_out=True
            )
            exits += more
            book.block_buys_today()
            return done(DAILY_LOSS_NOTE, [e["trade"] for e in exits], exits)
    if risk["day_pnl_pct"] <= DAY_BLOCK_BUYS_PNL and not risk["buys_blocked"]:
        book.block_buys_today()
        risk = {**risk, "buys_blocked": True}

    candidates = qualified_candidates(signals_map, now, profile)
    trades = [e["trade"] for e in exits]
    note = f"{label}: no qualified candidate to buy."
    if candidates:
        top = candidates[0]
        decision = {
            "action": "buy",
            "ticker": top["ticker"],
            "amount_usd": None,
            "reason": f"{label}: the top qualified candidate, taken without Hermes.",
        }
        executed, _skipped = _execute(
            book, [decision], quotes, snapshot, {top["ticker"]: top}, risk, now, profile=profile
        )
        trades += executed
        if executed:
            note = f"{label}: bought {top['ticker']}, the top qualified candidate."
    return done(note, trades, exits)


def run_shadow_session(
    account: PaperAccount,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One signals-only session on the shadow book: the race's control group.

    The champion profile's mechanical session (see
    :func:`_run_mechanical_session`) on the ``shadow`` book. Runs only
    once the race has started; returns ``{"trades": [...]}``.
    """
    now = now or now_et()
    if account.race_state() is None:
        return {"trades": []}
    return _run_mechanical_session(
        account.shadow(),
        CHAMPION,
        label="Shadow",
        quotes_fn=quotes_fn,
        signals_fn=signals_fn,
        now=now,
    )


def run_variant_sessions(
    account: PaperAccount,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """One mechanical session per started challenger book (Playbook v4).

    All challengers judge the same market, so the signals are computed
    once here and shared — each book then applies its own profile's
    gates to them. A challenger that has not been seeded yet (its name
    is missing from the race bookkeeping) sits the round out. Returns
    ``{name: trades}`` for the challengers that ran.
    """
    now = now or now_et()
    race = account.race_state()
    if race is None:
        return {}
    started = race.get("variants") or {}
    names = [name for name in CHALLENGERS if name in started]
    if not names:
        return {}
    tickers = list(WATCHLIST)
    for name in names:
        tickers += account.variant_book(name).held_tickers()
    tickers = list(dict.fromkeys(tickers))
    signals = signals_fn(tickers, now) if signals_fn is not None else build_signals(tickers, now)
    out: dict[str, list[dict[str, Any]]] = {}
    for name in names:
        result = _run_mechanical_session(
            account.variant_book(name),
            CHALLENGERS[name],
            label=f"Variant {name}",
            quotes_fn=quotes_fn,
            signals=signals,
            now=now,
        )
        out[name] = result["trades"]
    return out


def guardian_check(
    account: PaperAccount,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
    profile: Profile = CHAMPION,
    fill_fn: FillFn | None = None,
) -> list[dict[str, Any]]:
    """One code-only exit sweep over a single book (real, shadow, or lab).

    The guardian runs the same evaluation a full session runs — the -3%
    daily-loss flatten first, then the shared code exits under the
    book's profile — but it never asks Hermes, never buys, and never
    writes a session record: its exits show up in the book's trade log
    with their mechanical reasons, and nowhere else. Returns the trades
    that filled. ``fill_fn`` prices the fills; the default is the
    equity fill.
    """
    fill = fill_fn if fill_fn is not None else _equity_fill
    now = now or now_et()
    if not account.state()["positions"]:
        return []
    tickers = sorted(account.state()["positions"])
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    snapshot = account.snapshot(quotes)
    risk = _risk_view(account.state(), float(snapshot["total_value"]))
    if risk["halted"]:
        return []
    if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL:
        exits = flatten_positions(
            account,
            quotes,
            reason=DAILY_LOSS_REASON,
            rule="daily_loss",
            stop_out=True,
            fill_fn=fill,
        )
        account.block_buys_today()
        return [e["trade"] for e in exits]
    signals = signals_fn(tickers, now) if signals_fn is not None else build_signals(tickers, now)
    exits = _code_exits(account, signals, quotes, now, profile, fill_fn=fill)
    return [e["trade"] for e in exits]


def _alt_exit_decision(
    ticker: str,
    pos: Mapping[str, Any],
    price: float | None,
    signals: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> tuple[str | None, str | None, float] | None:
    """One altcoin position's tight exit evaluation: (rule, reason, peak).

    Jon's order for the altcoins: as soon as one starts sliding, sell.
    The rules, in order: the **hard stop** — price at or below 94% of
    the entry price, out whatever the path was; the **trailing slide
    stop** — price at or below 96% of the best price since entry (the
    peak is the third element, computed here and persisted by the
    caller at every evaluation, exit or not, so the ratchet survives
    restarts); the VWAP loss, as the champion's; the +2R profit target;
    and a 60-minute time stop for a trade that has not reached +1R.
    ``rule`` and ``reason`` are None when no exit has been earned.
    Returns None only when the position lacks the metadata (or the
    price) to judge it at all.
    """
    entry, rps = pos.get("entry_price"), pos.get("risk_per_share")
    if entry is None or rps is None or price is None:
        return None
    entry, rps = float(entry), float(rps)
    peak = max(float(pos.get("peak_price") or entry), price)
    if price <= entry * ALT_HARD_STOP_FRACTION:
        return "alt_stop", ALT_STOP_REASON, peak
    if price <= peak * ALT_TRAIL_FRACTION:
        return "alt_trailing", ALT_TRAIL_REASON, peak
    vwap_now = signals.get(ticker, {}).get("vwap")
    entry_vwap = pos.get("entry_vwap")
    if (
        entry_vwap is not None
        and entry > float(entry_vwap)
        and vwap_now is not None
        and price < float(vwap_now)
    ):
        return "alt_vwap", ALT_VWAP_REASON, peak
    if price >= entry + CHAMPION.target_r * rps:
        return "alt_target", ALT_TARGET_REASON, peak
    if _held_minutes(pos, now) >= ALT_TIME_STOP_MIN and price - entry < rps:
        return "alt_time", ALT_TIME_REASON, peak
    return None, None, peak


def _crypto_code_exits(
    book: PaperAccount,
    signals: Mapping[str, Mapping[str, Any]],
    quotes: Mapping[str, float],
    now: datetime,
) -> list[dict[str, Any]]:
    """The crypto book's mechanical exits, majors and altcoins alike.

    Majors are judged by the champion evaluation (:func:`_exit_decision`
    under the champion profile — same stops, same reasons); altcoins by
    the tight rules (:func:`_alt_exit_decision`), with the position's
    peak persisted at every evaluation so the trailing stop ratchets
    across sweeps and restarts. Fills pay the ticker's tier cost, and a
    stop exit — champion or altcoin — bans the ticker for the rest of
    the Eastern day.
    """
    exits: list[dict[str, Any]] = []
    for ticker, pos in sorted(book.positions_detail().items()):
        price = quotes.get(ticker)
        if price is None:
            continue
        if ticker in CRYPTO_MAJORS:
            evaluation = _exit_decision(ticker, pos, price, signals, now, CHAMPION)
            if evaluation is None:
                continue
            rule, reason, _stop = evaluation
        else:
            evaluation = _alt_exit_decision(ticker, pos, price, signals, now)
            if evaluation is None:
                continue
            rule, reason, peak = evaluation
            book.update_peak(ticker, peak)
        if rule is None or reason is None:
            continue
        try:
            trade = book.sell(ticker, "all", _crypto_fill("sell", ticker, price), reason)
        except RequestError:  # pragma: no cover - held a moment ago
            continue
        if rule in ("stop", "alt_stop", "alt_trailing"):
            book.note_stop_out(ticker)
        exits.append({"ticker": ticker, "rule": rule, "trade": trade})
    return exits


def crypto_guardian_check(
    book: PaperAccount,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """One code-only exit sweep over the crypto book (Playbook v6).

    The equity guardian's shape on the crypto book: the book's own -3%
    Eastern-day flatten first (at crypto fill costs), then the tiered
    code exits. It runs around the clock — the crypto market never
    closes, so neither does its stop-watching. Never buys, never writes
    a session record. Returns the trades that filled.
    """
    now = now or now_et()
    if not book.state()["positions"]:
        return []
    tickers = sorted(book.state()["positions"])
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    snapshot = book.snapshot(quotes)
    risk = _risk_view(book.state(), float(snapshot["total_value"]))
    if risk["halted"]:
        return []
    if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL:
        exits = flatten_positions(
            book,
            quotes,
            reason=DAILY_LOSS_REASON,
            rule="daily_loss",
            stop_out=True,
            fill_fn=_crypto_fill,
        )
        book.block_buys_today()
        return [e["trade"] for e in exits]
    signals = (
        signals_fn(tickers, now) if signals_fn is not None else build_crypto_signals(tickers, now)
    )
    exits = _crypto_code_exits(book, signals, quotes, now)
    return [e["trade"] for e in exits]


def run_crypto_session(
    account: PaperAccount,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One mechanical session on the crypto book (Playbook v6).

    The mechanical equity session's shape on a market that never
    closes: the book is seeded on first sight (see
    :meth:`PaperAccount.ensure_crypto`), valued on the crypto signals'
    own prices, judged by its own breakers — a -3% Eastern day flattens
    the book, -2% blocks new buys, a stopped-out coin is banned for the
    day, a 20% peak drawdown halts it — and then it buys the top-ranked
    qualified candidate under the champion gates and sizing, at the
    ticker's tier fill cost. Altcoin buys are sized against the tight
    hard stop (entry x 0.94), not the entry VWAP. There is no 15:55
    flatten and no Hermes: nothing here sleeps, and neither does the
    market. Returns ``{"trades": [...]}``.
    """
    now = now or now_et()
    if account.race_state() is None:
        return {"trades": []}
    account.ensure_crypto(now)
    book = account.crypto_book()
    state = book.state()
    tickers = list(dict.fromkeys([*CRYPTO_UNIVERSE, *sorted(state["positions"])]))
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    signals_map: Mapping[str, Mapping[str, Any]] = (
        signals_fn(tickers, now) if signals_fn is not None else build_crypto_signals(tickers, now)
    )
    for ticker, sig in signals_map.items():
        if sig.get("price") is not None:
            quotes[ticker] = float(sig["price"])
    snapshot = book.snapshot(quotes)
    risk = _risk_view(book.state(), float(snapshot["total_value"]))

    def done(
        note: str, trades: list[dict[str, Any]], exits: list[dict[str, Any]]
    ) -> dict[str, Any]:
        book.record_session(
            note,
            len(trades),
            qualified=[c["ticker"] for c in crypto_qualified_candidates(signals_map)],
            vetoed=[],
            code_exits=_exit_records(exits),
        )
        return {"trades": trades}

    if risk["halted"] or risk["drawdown_pct"] >= HALT_DRAWDOWN:
        if not risk["halted"]:
            book.set_halted()
        return {"trades": []}
    if snapshot["cash"] <= 0 and not snapshot["positions"]:
        return {"trades": []}

    if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL:
        exits = flatten_positions(
            book,
            quotes,
            reason=DAILY_LOSS_REASON,
            rule="daily_loss",
            stop_out=True,
            fill_fn=_crypto_fill,
        )
        book.block_buys_today()
        return done(DAILY_LOSS_NOTE, [e["trade"] for e in exits], exits)

    exits = _crypto_code_exits(book, signals_map, quotes, now)
    if exits:
        snapshot = book.snapshot(quotes)
        risk = _risk_view(book.state(), float(snapshot["total_value"]))
        if risk["day_pnl_pct"] <= DAY_FLATTEN_PNL and snapshot["positions"]:
            more = flatten_positions(
                book,
                quotes,
                reason=DAILY_LOSS_REASON,
                rule="daily_loss",
                stop_out=True,
                fill_fn=_crypto_fill,
            )
            exits += more
            book.block_buys_today()
            return done(DAILY_LOSS_NOTE, [e["trade"] for e in exits], exits)
    if risk["day_pnl_pct"] <= DAY_BLOCK_BUYS_PNL and not risk["buys_blocked"]:
        book.block_buys_today()
        risk = {**risk, "buys_blocked": True}

    candidates = crypto_qualified_candidates(signals_map)
    trades = [e["trade"] for e in exits]
    note = "Crypto: no qualified candidate to buy."
    if candidates:
        top = dict(candidates[0])
        if top["ticker"] not in CRYPTO_MAJORS:
            quote = quotes.get(top["ticker"])
            if quote is not None:
                fill = _crypto_fill("buy", top["ticker"], float(quote))
                top["stop_price"] = round(fill * ALT_HARD_STOP_FRACTION, 4)
        decision = {
            "action": "buy",
            "ticker": top["ticker"],
            "amount_usd": None,
            "reason": "Crypto: the top qualified candidate, taken without Hermes.",
        }
        executed, _skipped = _execute(
            book,
            [decision],
            quotes,
            snapshot,
            {top["ticker"]: top},
            risk,
            now,
            profile=CHAMPION,
            fill_fn=_crypto_fill,
        )
        trades += executed
        if executed:
            note = f"Crypto: bought {top['ticker']}, the top qualified candidate."
    return done(note, trades, exits)


def _execute(
    account: PaperAccount,
    decisions: list[dict[str, Any]],
    quotes: Mapping[str, float],
    snapshot: Mapping[str, Any],
    candidates: Mapping[str, Mapping[str, Any]],
    risk: Mapping[str, Any],
    now: datetime,
    *,
    profile: Profile = CHAMPION,
    fill_fn: FillFn | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fill decisions under the Playbook v2 gates, in order.

    Sells of held positions are free. A buy must name a qualified
    candidate, fit the position and daily-buy limits, not be stopped out
    or blocked by the daily loss breaker — and is sized by code from the
    profile's risk budget, with any suggested amount acting only as a cap.
    A candidate may carry a ``stop_price`` of its own (the crypto
    altcoins' hard stop), which then replaces the entry-VWAP stop for
    sizing. ``fill_fn`` prices the fills; the default is the equity fill.
    """
    fill = fill_fn if fill_fn is not None else _equity_fill
    total = float(snapshot["total_value"])
    cash = float(snapshot["cash"])
    invested = float(snapshot["positions_value"])
    held = {p["ticker"]: float(p["shares"]) for p in snapshot["positions"]}
    values = {p["ticker"]: float(p["value"]) for p in snapshot["positions"]}
    risk_pct = (
        profile.risk_pct / 2 if float(risk["drawdown_pct"]) >= HALVE_DRAWDOWN else profile.risk_pct
    )
    buys_left = max(0, MAX_BUYS_PER_DAY - int(risk["buys_today"]))
    stopped = set(risk["stopped_out"])
    entry_at = now.astimezone(ET).isoformat(timespec="seconds")
    executed: list[dict[str, Any]] = []
    skipped: list[str] = []
    for d in decisions:
        action, ticker = d["action"], d["ticker"]
        if action == "hold":
            continue
        if len(executed) >= MAX_SESSION_TRADES:
            skipped.append(f"{ticker} (session limit of {MAX_SESSION_TRADES} trades reached)")
            continue
        price = quotes.get(ticker)
        if action == "sell":
            if ticker not in held:
                skipped.append(f"{ticker} (not held)")
                continue
            if price is None:
                skipped.append(f"{ticker} (no live price)")
                continue
            want = d["shares"]
            count = held[ticker] if want == "all" else float(want)
            if count <= 0:
                skipped.append(f"{ticker} (sell amount was not above zero)")
                continue
            if count > held[ticker] + 1e-9:
                skipped.append(f"{ticker} (only {held[ticker]:g} shares held)")
                continue
            try:
                trade = account.sell(ticker, want, fill("sell", ticker, price), d["reason"])
            except RequestError as exc:
                skipped.append(f"{ticker} ({exc})")
                continue
            cash += float(trade["amount"])
            invested -= float(trade["amount"])
            held[ticker] -= float(trade["shares"])
            values[ticker] = values.get(ticker, 0.0) - float(trade["amount"])
            if held[ticker] <= 0:
                del held[ticker]
                values.pop(ticker, None)
            executed.append(trade)
            continue
        # -- a buy: gates first, then code sizing -------------------------
        if risk["buys_blocked"]:
            skipped.append(f"{ticker} (the daily loss limit blocks new buys today)")
            continue
        if ticker in stopped:
            skipped.append(f"{ticker} (stopped out earlier today — no re-entry)")
            continue
        cand = candidates.get(ticker)
        if cand is None:
            skipped.append(f"{ticker} (not a qualified candidate this session)")
            continue
        if buys_left <= 0:
            skipped.append(f"{ticker} (daily limit of {MAX_BUYS_PER_DAY} new buys reached)")
            continue
        if ticker not in held and len(held) >= MAX_POSITIONS:
            skipped.append(f"{ticker} (position limit of {MAX_POSITIONS} reached)")
            continue
        if price is None:
            skipped.append(f"{ticker} (no live price)")
            continue
        vwap = cand.get("vwap")
        stop = float(vwap) if vwap is not None else round(price * 0.99, 4)
        stop_override = cand.get("stop_price")
        if stop_override is not None:
            stop = float(stop_override)
        if stop >= price:
            stop = round(price * 0.99, 4)
        risk_per_share = price - stop
        amount = risk_pct * total / risk_per_share * price
        cap = d.get("amount_usd")
        if cap is not None:
            amount = min(amount, float(cap))
        amount = min(amount, MAX_POSITION_FRACTION * total - values.get(ticker, 0.0))
        amount = min(amount, MAX_INVESTED_FRACTION * total - invested)
        amount = min(amount, cash)
        shares = round(amount / price, 4)
        amount = round(shares * price, 2)
        if shares <= 0 or amount <= 0:
            skipped.append(f"{ticker} (the risk limits leave no room for a position)")
            continue
        try:
            trade = account.buy(
                ticker,
                amount,
                fill("buy", ticker, price),
                d["reason"],
                stop_price=stop,
                entry_vwap=float(vwap) if vwap is not None else None,
                entry_at=entry_at,
            )
        except RequestError as exc:
            skipped.append(f"{ticker} ({exc})")
            continue
        account.note_buy()
        buys_left -= 1
        cash -= amount
        invested += amount
        held[ticker] = held.get(ticker, 0.0) + float(trade["shares"])
        values[ticker] = values.get(ticker, 0.0) + amount
        executed.append(trade)
    return executed, skipped


def _last_session_at(account: PaperAccount) -> datetime | None:
    last = account.state()["last_session"]
    if not last:
        return None
    try:
        return datetime.fromisoformat(last["at"])
    except (KeyError, ValueError):  # pragma: no cover - defensive
        return None


def _flatten_due(account: PaperAccount, now: datetime) -> bool:
    """True when the 15:55 close-out still has to run today."""
    if now.weekday() >= 5 or now.astimezone(ET).time() < FLATTEN_TIME:
        return False
    risk = account.state()["risk"]
    return bool(risk.get("flattened_day") != now.astimezone(ET).date().isoformat())


def _positions_open(account: PaperAccount) -> bool:
    """True when any book holds a position the guardian should watch."""
    if account.held_tickers():
        return True
    if account.race_state() is None:
        return False
    return any(book.held_tickers() for _name, book in account.lab_books())


def _crypto_positions_open(account: PaperAccount) -> bool:
    """True when the crypto book holds a position (Playbook v6)."""
    if account.race_state() is None:
        return False
    return bool(account.crypto_book().held_tickers())


def next_crypto_tick_after(now: datetime) -> datetime:
    """The next 30-minute crypto tick strictly after ``now`` (Eastern).

    The crypto book's sessions sit on the clock's :00/:30 marks, around
    the clock — the market never closes, so neither does the cadence.
    """
    now = now.astimezone(ET)
    tick = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)
    if tick <= now:
        tick += timedelta(minutes=30)
    return tick


def crypto_tick_at(now: datetime) -> datetime:
    """The crypto tick at or just before ``now``: its 30-minute slot start."""
    now = now.astimezone(ET)
    return now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)


def next_wake(account: PaperAccount, now: datetime) -> datetime:
    """When the loop should next wake, given the account and the clock.

    The earliest of: the next session slot, the 15:55 flatten, the next
    crypto tick (Playbook v6: every 30 minutes around the clock), and —
    while any position is open — the next five-minute guardian tick:
    for equity positions only while the market is open, but for a
    crypto position at any hour, because that market never closes. A
    flatten already due wakes immediately.
    """
    now = now.astimezone(ET)
    if _flatten_due(account, now):
        return now
    wakes = [next_session_after(now), next_crypto_tick_after(now)]
    if now.weekday() < 5:
        flat_at = now.replace(
            hour=FLATTEN_TIME.hour, minute=FLATTEN_TIME.minute, second=0, microsecond=0
        )
        if flat_at > now:
            wakes.append(flat_at)
        if market_open(now) and now.time() < FLATTEN_TIME and _positions_open(account):
            wakes.append(now + GUARDIAN_INTERVAL)
    if _crypto_positions_open(account):
        wakes.append(now + GUARDIAN_INTERVAL)
    return min(wakes)


def run_scheduled_slot(
    account: PaperAccount,
    hermes: HermesClient | None = None,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """What one scheduled loop slot runs — the loop's decision, factored out.

    Panel mode off, this is an ordinary full session. Panel mode on,
    the real book's sessions belong to the panel, so the slot runs only
    the mechanical books — the shadow and the challengers, exactly as
    they run after any session — and reports the real book left
    waiting. The guardian and the 15:55 flatten are not slot business
    and are untouched either way.
    """
    now = now or now_et()
    if account.panel_mode():
        run_shadow_session(account, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)
        run_variant_sessions(account, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)
        return {
            "at": now.astimezone(ET).isoformat(timespec="seconds"),
            "note": (
                "Panel mode is on — the real book waits for the panel; "
                "the shadow and lab sessions ran without it."
            ),
            "decisions": [],
            "executed": [],
        }
    return run_session(account, hermes, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now)


def run_loop(  # pragma: no cover - blocks forever, like serve
    account: PaperAccount,
    hermes: HermesClient | None = None,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
) -> None:
    """Fire sessions at the scheduled slots, weekdays only, forever.

    A slot is skipped when a session already ran within the last 10 minutes
    (say the loop restarted, or Jon tapped "act now" just before the slot).
    The 15:55 end-of-day flatten is code-only and runs once, on time,
    whether or not a session is due, and it flattens every book — real,
    shadow, and the Playbook v4 lab. Between sessions, while any position
    is open in any book, the guardian re-checks the code exits every
    five minutes (Playbook v3) — it never asks Hermes and never writes a
    session record. While panel mode is on (Playbook v5), a slot runs
    only the mechanical books via :func:`run_scheduled_slot`; the real
    book's sessions are the panel's to convene.

    Playbook v6 adds the crypto cadence alongside all of that, never
    instead of it: a crypto session every 30 minutes around the clock,
    and guardian sweeps covering the crypto book whenever it holds a
    position — so outside equity hours the loop still wakes at least
    every five minutes while a crypto position is open. The 15:55
    flatten never touches the crypto book.
    """
    fired: set[str] = set()
    crypto_fired: set[str] = set()
    last_guardian: datetime | None = None
    print(
        "trader paper loop: sessions every 30 minutes, 9:30-16:00 ET, Mon-Fri; "
        "crypto sessions every 30 minutes around the clock; "
        "guardian exit checks every 5 minutes while positions are open; flatten at 15:55",
        flush=True,
    )
    while True:
        now = now_et()
        if _flatten_due(account, now):
            books = [account, *(book for _name, book in account.lab_books())]
            tickers = list(
                dict.fromkeys([*WATCHLIST, *(t for book in books for t in book.held_tickers())])
            )
            details = quotes_fn(tickers)
            quotes = prices_from_details(details)
            exits: list[dict[str, Any]] = []
            for book in books:
                exits += flatten_positions(book, quotes, mark_day_done=True)
            print(
                f"[{now.isoformat(timespec='seconds')}] end-of-day flatten: "
                f"{len(exits)} position(s) sold",
                flush=True,
            )
            continue
        slot = next_session_after(now - timedelta(minutes=1))
        if slot <= now and slot.weekday() < 5:
            key = slot.isoformat()
            if key not in fired:
                fired.add(key)
                last = _last_session_at(account)
                if last is not None and now - last < timedelta(minutes=10):
                    print(f"[{key}] slot skipped: a session ran recently", flush=True)
                else:
                    result = run_scheduled_slot(
                        account, hermes, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now
                    )
                    print(
                        f"[{result['at']}] session: {result['note']} "
                        f"({len(result['executed'])} trade(s))",
                        flush=True,
                    )
                continue
        tick = crypto_tick_at(now)
        tick_key = f"crypto:{tick.isoformat()}"
        if tick_key not in crypto_fired:
            crypto_fired.add(tick_key)
            result = run_crypto_session(account, quotes_fn=quotes_fn, now=now)
            if result["trades"]:
                print(
                    f"[{now.isoformat(timespec='seconds')}] crypto session: "
                    f"{len(result['trades'])} trade(s)",
                    flush=True,
                )
            continue
        equity_guardian = (
            market_open(now) and now.time() < FLATTEN_TIME and _positions_open(account)
        )
        crypto_open = _crypto_positions_open(account)
        if (equity_guardian or crypto_open) and (
            last_guardian is None or now - last_guardian >= timedelta(minutes=4)
        ):
            trades: list[dict[str, Any]] = []
            if equity_guardian:
                trades += guardian_check(
                    account, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now
                )
                for name, book in account.lab_books():
                    profile = CHAMPION if name == "champion" else CHALLENGERS[name]
                    trades += guardian_check(
                        book, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now, profile=profile
                    )
            if crypto_open:
                trades += crypto_guardian_check(account.crypto_book(), quotes_fn=quotes_fn, now=now)
            last_guardian = now
            if trades:
                print(
                    f"[{now.isoformat(timespec='seconds')}] guardian: {len(trades)} exit(s) filled",
                    flush=True,
                )
            continue
        wake = next_wake(account, now)
        wait = max(1.0, min((wake - now).total_seconds(), 1800.0))
        time_module.sleep(wait)
