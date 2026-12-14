"""Hermes decision sessions for the paper account.

A session values the account at live prices, shows Hermes the account and
the market, validates every decision it makes against the account's real
rules (watchlist, cash on hand, shares actually held, at most five trades),
and fills what survives at the current quote. If Hermes cannot be reached
or its reply is unusable, the session simply makes no trades and says so in
its note — a Hermes failure is never an error Jon has to look at.

Sessions run every 30 minutes while the market is open — 9:30 to 16:00
Eastern, Monday to Friday, from ``trader paper loop``; the app can also ask
for one right now. The schedule table lives here so the loop and the API's
``next_session_at`` agree.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from trader.hermes import HermesClient, HermesError
from trader.paper import WATCHLIST, PaperAccount, get_quote_details, now_et, prices_from_details
from trader.service import RequestError

ET = ZoneInfo("America/New_York")


def _session_times() -> tuple[tuple[int, int], ...]:
    """Every 30 minutes from the 9:30 open to the 16:00 close, inclusive."""
    slots = []
    minutes = 9 * 60 + 30
    while minutes <= 16 * 60:
        slots.append((minutes // 60, minutes % 60))
        minutes += 30
    return tuple(slots)


#: When Hermes looks at the market: every half hour while it is open.
SESSION_TIMES = _session_times()

#: The most trades one session may execute, however many Hermes asks for.
MAX_SESSION_TRADES = 5

EMPTY_NOTE = "Account is empty — add fake money in the app to give Hermes something to work with."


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
) -> dict[str, Any]:
    """What Hermes sees: the account, the watchlist quotes, recent trades."""
    positions = [
        {
            "ticker": p["ticker"],
            "shares": p["shares"],
            "avg_cost": p["avg_cost"],
            "price": p["price"],
            "pnl_pct": p["pnl_pct"],
            **_intraday(details.get(p["ticker"])),
        }
        for p in snapshot["positions"]
    ]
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
    }


def run_session(
    account: PaperAccount,
    hermes: HermesClient | None = None,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one decision session; returns ``{at, note, decisions, executed}``.

    ``decisions`` is Hermes's parsed reply (empty when Hermes failed);
    ``executed`` is the trades that were actually filled.
    """
    now = now or now_et()
    at = now.astimezone(ET).isoformat(timespec="seconds")
    state = account.state()
    tickers = list(dict.fromkeys([*WATCHLIST, *sorted(state["positions"])]))
    details = quotes_fn(tickers)
    quotes = prices_from_details(details)
    snapshot = account.snapshot(quotes)

    if snapshot["cash"] <= 0 and not snapshot["positions"]:
        account.record_session(EMPTY_NOTE, 0)
        return {"at": at, "note": EMPTY_NOTE, "decisions": [], "executed": []}

    context = build_context(state, snapshot, details, now)
    client = hermes or HermesClient()
    try:
        reply = client.decide(context)
    except HermesError as exc:
        note = f"Hermes couldn't be reached this session, so nothing was traded. ({exc})"
        account.record_session(note, 0)
        return {"at": at, "note": note, "decisions": [], "executed": []}

    executed, skipped = _execute(account, reply["decisions"], quotes, snapshot)
    note = reply["note"]
    if skipped:
        note = f"{note} Skipped: {'; '.join(skipped)}."
    account.record_session(note, len(executed))
    return {"at": at, "note": note, "decisions": reply["decisions"], "executed": executed}


def _execute(
    account: PaperAccount,
    decisions: list[dict[str, Any]],
    quotes: Mapping[str, float],
    snapshot: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate decisions against the account, in order, and fill what passes."""
    cash = float(snapshot["cash"])
    held = {p["ticker"]: float(p["shares"]) for p in snapshot["positions"]}
    tradable = set(WATCHLIST) | set(held)
    executed: list[dict[str, Any]] = []
    skipped: list[str] = []
    for d in decisions:
        action, ticker = d["action"], d["ticker"]
        if action == "hold":
            continue
        if len(executed) >= MAX_SESSION_TRADES:
            skipped.append(f"{ticker} (session limit of {MAX_SESSION_TRADES} trades reached)")
            continue
        if ticker not in tradable:
            skipped.append(f"{ticker} (not on the watchlist)")
            continue
        price = quotes.get(ticker)
        if price is None:
            skipped.append(f"{ticker} (no live price)")
            continue
        try:
            if action == "buy":
                amount = float(d["amount_usd"])
                if amount <= 0:
                    skipped.append(f"{ticker} (buy amount was not above zero)")
                    continue
                if amount > cash + 1e-9:
                    skipped.append(f"{ticker} (not enough cash for ${amount:,.0f})")
                    continue
                trade = account.buy(ticker, amount, price, d["reason"])
                cash -= amount
                held[ticker] = held.get(ticker, 0.0) + float(trade["shares"])
            else:  # sell
                if ticker not in held:
                    skipped.append(f"{ticker} (not held)")
                    continue
                want = d["shares"]
                count = held[ticker] if want == "all" else float(want)
                if count <= 0:
                    skipped.append(f"{ticker} (sell amount was not above zero)")
                    continue
                if count > held[ticker] + 1e-9:
                    skipped.append(f"{ticker} (only {held[ticker]:g} shares held)")
                    continue
                trade = account.sell(ticker, want, price, d["reason"])
                cash += float(trade["amount"])
                held[ticker] -= float(trade["shares"])
                if held[ticker] <= 0:
                    del held[ticker]
        except RequestError as exc:
            skipped.append(f"{ticker} ({exc})")
            continue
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


def run_loop(  # pragma: no cover - blocks forever, like serve
    account: PaperAccount,
    hermes: HermesClient | None = None,
    *,
    quotes_fn: Callable[[list[str]], dict[str, dict[str, float | None]]] = get_quote_details,
) -> None:
    """Fire sessions at the scheduled slots, weekdays only, forever.

    A slot is skipped when a session already ran within the last 10 minutes
    (say the loop restarted, or Jon tapped "act now" just before the slot).
    """
    fired: set[str] = set()
    print("trader paper loop: sessions every 30 minutes, 9:30-16:00 ET, Mon-Fri", flush=True)
    while True:
        now = now_et()
        slot = next_session_after(now - timedelta(minutes=1))
        if slot <= now and slot.weekday() < 5:
            key = slot.isoformat()
            if key not in fired:
                fired.add(key)
                last = _last_session_at(account)
                if last is not None and now - last < timedelta(minutes=10):
                    print(f"[{key}] slot skipped: a session ran recently", flush=True)
                else:
                    result = run_session(account, hermes, quotes_fn=quotes_fn, now=now)
                    print(
                        f"[{result['at']}] session: {result['note']} "
                        f"({len(result['executed'])} trade(s))",
                        flush=True,
                    )
                continue
        wait = max(1.0, min((slot - now).total_seconds(), 1800.0))
        time.sleep(wait)
