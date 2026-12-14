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
"""

from __future__ import annotations

import time as time_module
from collections.abc import Callable, Mapping
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from trader.hermes import HermesClient, HermesError
from trader.paper import WATCHLIST, PaperAccount, get_quote_details, now_et, prices_from_details
from trader.service import RequestError
from trader.signals import build_signals, qualified_candidates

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

#: Risk budget per trade, as a fraction of total account value...
BASE_RISK = 0.01
#: ...halved once the drawdown from the peak reaches this.
HALVED_RISK = 0.005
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
#: The profit target, in multiples of the per-share risk (R).
TARGET_R = 2.0
#: A trade that has not reached +1R within this many minutes is closed.
TIME_STOP_MINUTES = 90
#: Everything is sold at this time, every day — no overnight holds.
FLATTEN_TIME = time(15, 55)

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

_RULE_LABELS = {
    "stop": "the stop-loss rule",
    "vwap": "the VWAP rule",
    "target": "the profit target",
    "time": "the 90-minute time stop",
    "flatten": "the end-of-day flatten rule",
    "daily_loss": "the daily-loss flatten rule",
}

#: An injected signal builder for tests: (tickers, now) -> signal snapshots.
SignalsFn = Callable[[list[str], datetime], Mapping[str, Mapping[str, Any]]]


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
        "qualified_candidates": [
            {
                "ticker": c["ticker"],
                "price": c["price"],
                "vwap": c["vwap"],
                "band_pct": c["band_pct"],
                "ret_from_open": c["ret_from_open"],
                "rs": c["rs"],
                "rs_rank": c["rs_rank"],
                "rvol": c["rvol"],
            }
            for c in (candidates or [])
        ],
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
) -> list[dict[str, Any]]:
    """Sell everything held at ``quotes``; returns the exit records.

    This is code, not a decision: the 15:55 close-out, the -3% daily-loss
    flatten and the ``trader paper flatten`` command all land here.
    """
    exits: list[dict[str, Any]] = []
    for ticker in account.held_tickers():
        price = quotes.get(ticker)
        if price is None:
            continue
        try:
            trade = account.sell(ticker, "all", price, reason)
        except RequestError:  # pragma: no cover - held a moment ago
            continue
        if stop_out:
            account.note_stop_out(ticker)
        exits.append({"ticker": ticker, "rule": rule, "trade": trade})
    if mark_day_done:
        account.mark_flattened()
    return exits


def _code_exits(
    account: PaperAccount,
    signals: Mapping[str, Mapping[str, Any]],
    quotes: Mapping[str, float],
    now: datetime,
) -> list[dict[str, Any]]:
    """The mechanical exits, evaluated for every position before Hermes.

    In order: the hard stop, the VWAP loss (entered above VWAP, now below
    it), the +2R profit target, and the 90-minute time stop for a trade
    that has not reached +1R. A stop-loss exit also bans the ticker for
    the rest of the day.
    """
    exits: list[dict[str, Any]] = []
    for ticker, pos in sorted(account.positions_detail().items()):
        entry, stop, rps = pos.get("entry_price"), pos.get("stop_price"), pos.get("risk_per_share")
        price = quotes.get(ticker)
        if entry is None or stop is None or rps is None or price is None:
            continue
        entry, stop, rps = float(entry), float(stop), float(rps)
        rule: str | None = None
        reason: str | None = None
        if price <= stop:
            rule, reason = "stop", STOP_REASON
        else:
            vwap_now = signals.get(ticker, {}).get("vwap")
            entry_vwap = pos.get("entry_vwap")
            if (
                entry_vwap is not None
                and entry > float(entry_vwap)
                and vwap_now is not None
                and price < float(vwap_now)
            ):
                rule, reason = "vwap", VWAP_REASON
            elif price >= entry + TARGET_R * rps:
                rule, reason = "target", TARGET_REASON
            elif _held_minutes(pos, now) >= TIME_STOP_MINUTES and price - entry < rps:
                rule, reason = "time", TIME_REASON
        if rule is None or reason is None:
            continue
        try:
            trade = account.sell(ticker, "all", price, reason)
        except RequestError:  # pragma: no cover - held a moment ago
            continue
        if rule == "stop":
            account.note_stop_out(ticker)
        exits.append({"ticker": ticker, "rule": rule, "trade": trade})
    return exits


def run_session(
    account: PaperAccount,
    hermes: HermesClient | None = None,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    signals_fn: SignalsFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one Playbook v2 session; returns ``{at, note, decisions, executed}``.

    ``decisions`` is Hermes's parsed reply (empty when it was not asked or
    failed); ``executed`` is every trade that filled, code exits first.
    """
    now = now or now_et()
    at = now.astimezone(ET).isoformat(timespec="seconds")
    state = account.state()
    tickers = list(dict.fromkeys([*WATCHLIST, *sorted(state["positions"])]))
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    snapshot = account.snapshot(quotes)  # also rolls the day / peak counters
    risk = _risk_view(account.state(), float(snapshot["total_value"]))

    notes: list[str] = []
    backfilled = account.backfill_metadata(now)
    if backfilled:
        notes.append(f"Picked up existing positions under the new rules: {', '.join(backfilled)}.")

    def finish(
        note: str,
        executed: list[dict[str, Any]],
        *,
        qualified: list[str] | None = None,
        code_exits: list[dict[str, Any]] | None = None,
        decisions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        full = " ".join(part for part in [*notes, note] if part)
        account.record_session(
            full,
            len(executed),
            qualified=qualified or [],
            code_exits=_exit_records(code_exits or []),
        )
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
    if not candidates and not snapshot["positions"]:
        return finish(NO_CANDIDATES_NOTE, [e["trade"] for e in exits], code_exits=exits)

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
    client = hermes or HermesClient()
    try:
        reply = client.decide(context)
    except HermesError as exc:
        note = f"Hermes couldn't be reached this session, so nothing new was traded. ({exc})"
        return finish(
            note,
            [e["trade"] for e in exits],
            qualified=qualified,
            code_exits=exits,
        )

    candidate_map = {c["ticker"]: c for c in candidates}
    executed, skipped = _execute(
        account, reply["decisions"], quotes, snapshot, candidate_map, risk, now
    )
    if exits:
        notes.append(_exits_summary(exits))
    note = reply["note"]
    if skipped:
        note = f"{note} Skipped: {'; '.join(skipped)}."
    return finish(
        note,
        [e["trade"] for e in exits] + executed,
        qualified=qualified,
        code_exits=exits,
        decisions=reply["decisions"],
    )


def _execute(
    account: PaperAccount,
    decisions: list[dict[str, Any]],
    quotes: Mapping[str, float],
    snapshot: Mapping[str, Any],
    candidates: Mapping[str, Mapping[str, Any]],
    risk: Mapping[str, Any],
    now: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fill Hermes's decisions under the Playbook v2 gates, in order.

    Sells of held positions are free. A buy must name a qualified
    candidate, fit the position and daily-buy limits, not be stopped out
    or blocked by the daily loss breaker — and is sized by code from the
    risk budget, with Hermes's amount acting only as a cap.
    """
    total = float(snapshot["total_value"])
    cash = float(snapshot["cash"])
    invested = float(snapshot["positions_value"])
    held = {p["ticker"]: float(p["shares"]) for p in snapshot["positions"]}
    values = {p["ticker"]: float(p["value"]) for p in snapshot["positions"]}
    risk_pct = HALVED_RISK if float(risk["drawdown_pct"]) >= HALVE_DRAWDOWN else BASE_RISK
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
                trade = account.sell(ticker, want, price, d["reason"])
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
                price,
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
        held[ticker] = held.get(ticker, 0.0) + shares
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
    whether or not a session is due.
    """
    fired: set[str] = set()
    print(
        "trader paper loop: sessions every 30 minutes, 9:30-16:00 ET, Mon-Fri; flatten at 15:55",
        flush=True,
    )
    while True:
        now = now_et()
        if _flatten_due(account, now):
            tickers = list(dict.fromkeys([*WATCHLIST, *account.held_tickers()]))
            details = quotes_fn(tickers)
            exits = flatten_positions(account, prices_from_details(details), mark_day_done=True)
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
                    result = run_session(
                        account, hermes, quotes_fn=quotes_fn, signals_fn=signals_fn, now=now
                    )
                    print(
                        f"[{result['at']}] session: {result['note']} "
                        f"({len(result['executed'])} trade(s))",
                        flush=True,
                    )
                continue
        wake = slot
        if now.weekday() < 5:
            flat_at = now.replace(hour=15, minute=55, second=0, microsecond=0)
            if now < flat_at < wake:
                wake = flat_at
        wait = max(1.0, min((wake - now).total_seconds(), 1800.0))
        time_module.sleep(wait)
