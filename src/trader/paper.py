"""The paper-trading account Hermes manages for Jon.

This is a test account with fake money. Jon adds $50 or $100 at a time from
the phone app, and Hermes (the house AI on Athena) day-trades it at live
prices — a session every half hour while the market is open, and whenever
Jon taps "act now". There is no broker anywhere in this module and no real order can ever
be placed: a "trade" is just an entry in a JSON file, filled at the current
quote less the slippage in :func:`fill_price`.

State lives in one JSON file so two processes can share it: the API server
(``trader serve``) and the session loop (``trader paper loop``). Every read
and write happens under an flock on a sibling lock file, and writes are
atomic (temp file + rename), so the two never interleave or tear the file.

Playbook v3 keeps a second book in the same file, under the ``shadow``
key: a signals-only twin of the account that trades the same gates with no
Hermes involved, plus a SPY buy-and-hold line, so the three can be scored
against each other over a 60-trading-day race (see :meth:`scorecard`).
A :class:`PaperAccount` with ``section="shadow"`` reads and writes that
book through exactly the same code as the real one.

Playbook v4 adds the experiment lab: four more books under ``lab_<name>``
sections, one per challenger profile in :mod:`trader.profiles`, seeded
and deposit-mirrored exactly like the shadow. Each book also remembers
its closed trades (for win rate) and a sampled value history (for max
drawdown), which the scorecard's ``variants`` array reports.

Playbook v5 adds the four-seat panel: a ``panel_mode`` flag at the top
level of the file. While it is on, the loop leaves the real book's
sessions to an external panel cycle (see :mod:`trader.session`); panel
sessions store their votes and consensus outcomes in the session record,
under the same kept-in-the-file rule as the other Playbook extras.

Playbook v6 adds the crypto challenger: one more book, under
``lab_crypto``, trading BTC, ETH and six altcoins around the clock on
the same champion gates, adapted to a market that never closes. By
Jon's order its stake is a split of the pot — seeded once at
:data:`CRYPTO_SEED` ($75, half of the $150 the lab started with) and
receiving half of every later deposit, where the other books are
mirrored in full (the per-book ``mirror_fraction`` in the race
bookkeeping). Its fills pay crypto-grade slippage per tier instead of
the equity 5bp — see :func:`trader.session.crypto_slippage_bps`.

Playbook v7 changes no trading at all: it opens the lab up to the app.
:meth:`PaperAccount.lab_snapshot` serves one book in full — positions
with their stops, its own trade log — so every line on the scorecard,
the crypto book included, can be tapped open and read.
"""

from __future__ import annotations

import json
import math
import os
import threading
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from trader.profiles import CHALLENGERS, variant_section
from trader.service import RequestError

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Unix fallback, Nexus is Linux
    fcntl = None  # type: ignore[assignment]

ET = ZoneInfo("America/New_York")

#: The tickers Hermes may trade. It can also sell anything the account holds.
WATCHLIST: list[str] = [
    "SPY",
    "QQQ",
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AMD",
    "AVGO",
    "COST",
]

#: The only deposits the app offers: fake money, $50 or $100 at a time.
DEPOSIT_AMOUNTS = (50.0, 100.0)

#: Trading days in the Playbook v3 three-way race (see :meth:`PaperAccount.scorecard`).
RACE_WINDOW_DAYS = 60

#: A challenger becomes eligible for promotion only after this many race
#: trading days (Playbook v4) — before that, the standings are mostly noise.
PROMOTION_MIN_DAYS = 20

#: The Playbook v6 crypto challenger's name, state section and economics.
#: Its stake is a split of the pot by Jon's order: seeded once at $75 —
#: half of the $150 the lab started with — and thereafter receiving half
#: of each deposit the real account receives, where every other book is
#: mirrored in full.
CRYPTO_NAME = "crypto"
CRYPTO_SECTION = "lab_crypto"
CRYPTO_SEED = 75.0
CRYPTO_MIRROR_FRACTION = 0.5

#: Cap on each book's sampled value history; at a sample per touch this is
#: many months of sessions, guardian ticks and scorecard reads.
VALUE_HISTORY_CAP = 5000


def slippage_bps() -> float:
    """The fill cost in basis points per side, from ``TRADER_SLIPPAGE_BPS``.

    Defaults to 5bp; 0 disables slippage entirely. A malformed value
    falls back to the default rather than breaking trading.
    """
    try:
        return float(os.environ.get("TRADER_SLIPPAGE_BPS", "5"))
    except ValueError:
        return 5.0


def fill_price(action: str, quote: float, bps: float | None = None) -> float:
    """The effective fill price for a quote: worse than the quote by the cost.

    Buys pay ``quote * (1 + c)`` and sells receive ``quote * (1 - c)``,
    with ``c`` the slippage fraction. Decisions are always evaluated
    against the quote; only the fill moves. ``bps`` pins the cost for
    this fill — the Playbook v6 crypto tiers pass theirs — and the
    default None reads :func:`slippage_bps`, the equity cost (the
    ``TRADER_SLIPPAGE_BPS`` override governs equities only, never the
    crypto tiers).
    """
    cost = (slippage_bps() if bps is None else bps) / 10_000.0
    if cost == 0.0:
        return quote
    return quote * (1.0 + cost) if action == "buy" else quote * (1.0 - cost)


_FALLBACK_LOCK = threading.Lock()


def now_et() -> datetime:
    return datetime.now(ET)


def default_state_path() -> Path:
    return Path(os.environ.get("TRADER_PAPER_STATE", "paper/state.json"))


#: The per-day risk counters (Playbook v2): what the circuit breakers read.
_RISK_SEED: dict[str, Any] = {
    "day": None,  # the Eastern date these counters belong to
    "day_start_value": None,  # account value at the day's first snapshot
    "buys_today": 0,
    "buys_blocked": False,  # latched by the -2% daily loss breaker
    "stopped_out": [],  # tickers stopped out today: no re-buying them today
    "flattened_day": None,  # the date the end-of-day flatten last ran
}


def _seed() -> dict[str, Any]:
    return {
        "cash": 0.0,
        "deposits_total": 0.0,
        "positions": {},
        "trades": [],
        "closed": [],  # one {at, ticker, pnl} per sell fill (Playbook v4)
        "value_history": [],  # total value sampled at each touch (Playbook v4)
        "last_session": None,
        "risk": dict(_RISK_SEED),
        "peak_value": None,  # the account's all-time high water mark
        "halted": False,  # latched by the -20% drawdown breaker, cleared by a deposit
    }


def _round_shares(value: float) -> float:
    return round(value, 4)


class PaperAccount:
    """One paper account in one JSON file, safe across processes.

    With ``section=None`` (the default) the account is the file's
    top-level book — Jon's real paper account. With ``section="shadow"``
    it is the book stored under that key of the same file: the Playbook
    v3 signals-only twin, sharing the file and its lock but nothing else.
    """

    def __init__(self, path: str | Path | None = None, *, section: str | None = None) -> None:
        self.path = Path(path) if path is not None else default_state_path()
        self.section = section

    def shadow(self) -> PaperAccount:
        """The signals-only twin book that lives in the same state file."""
        return PaperAccount(self.path, section="shadow")

    def variant_book(self, name: str) -> PaperAccount:
        """One Playbook v4 challenger book (``lab_<name>``) in the same file."""
        return PaperAccount(self.path, section=variant_section(name))

    def crypto_book(self) -> PaperAccount:
        """The Playbook v6 crypto challenger book (``lab_crypto``)."""
        return PaperAccount(self.path, section=CRYPTO_SECTION)

    def lab_books(self) -> list[tuple[str, PaperAccount]]:
        """Every book in the file after the real one: shadow, then challengers.

        The loop's guardian and flatten iterate this so a new book joins
        the shared machinery by existing, not by being named in the loop.
        The Playbook v6 crypto book is deliberately *not* here: it never
        flattens at 15:55 and its exits are its own, so the loop drives
        it separately (see :mod:`trader.session`).
        """
        books: list[tuple[str, PaperAccount]] = [("champion", self.shadow())]
        books += [(name, self.variant_book(name)) for name in CHALLENGERS]
        return books

    def lab_book(self, name: str) -> PaperAccount | None:
        """The book behind a lab-view name, or None when the name is unknown.

        ``champion`` is the signals-only shadow; the four challengers and
        the crypto book answer to their scorecard ``variants`` names.
        """
        if name == "champion":
            return self.shadow()
        if name in CHALLENGERS:
            return self.variant_book(name)
        if name == CRYPTO_NAME:
            return self.crypto_book()
        return None

    def lab_base(self, name: str) -> float:
        """The return base a lab book is scored against (0 before the race).

        The champion shares the race's own base — the start value plus
        every deposit mirrored in since. Each variant's base is recorded
        in the race bookkeeping when the book was seeded: the challengers
        at the real account's then-value, the crypto book at its $75.
        """
        race = self.race_state()
        if race is None:
            return 0.0
        if name == "champion":
            return round(float(race["start_value"]) + float(race.get("deposits") or 0.0), 2)
        info = (race.get("variants") or {}).get(name)
        if not isinstance(info, dict):
            return 0.0
        return float(info.get("base") or 0.0)

    def lab_snapshot(self, name: str, quotes: Mapping[str, float]) -> dict[str, Any] | None:
        """One lab book in full, for the app's lab view; None for strangers.

        The scorecard's one-line summary of a book, opened up: its cash
        and total value at ``quotes``, its return against its own base,
        its positions with the stop each one is judged against, its
        newest 50 trades, and how many buys it has made today. Reading
        it values the book exactly the way the scorecard read does.
        """
        book = self.lab_book(name)
        if book is None:
            return None
        snap = book.snapshot(quotes)
        detail = book.positions_detail()
        positions = [
            {
                "ticker": pos["ticker"],
                "shares": pos["shares"],
                "avg_cost": pos["avg_cost"],
                "price": pos["price"],
                "pnl_pct": pos["pnl_pct"],
                "stop_price": (detail.get(pos["ticker"]) or {}).get("stop_price"),
            }
            for pos in snap["positions"]
        ]
        base = self.lab_base(name)
        value = float(snap["total_value"])
        risk = book.state()["risk"]
        return {
            "name": name,
            "cash": snap["cash"],
            "value": value,
            "base": round(base, 2),
            "return_pct": round(value / base - 1.0, 4) if base > 0 else 0.0,
            "positions": positions,
            "trades": book.trades(50),
            "day": {"buys_today": int(risk.get("buys_today") or 0)},
        }

    # -- file handling ----------------------------------------------------

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is None:  # pragma: no cover - non-Unix fallback
            with _FALLBACK_LOCK:
                yield
            return
        fd = os.open(self.path.with_suffix(self.path.suffix + ".lock"), os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _load_file(self) -> dict[str, Any]:
        """The whole state file as stored; {} when it cannot be read."""
        try:
            data = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _load(self) -> dict[str, Any]:
        raw = self._load_file()
        if self.section is None:
            book: Any = raw if "cash" in raw else {}
        else:
            sub = raw.get(self.section)
            book = sub if isinstance(sub, dict) and "cash" in sub else {}
        seed = _seed()
        seed.update(book)
        risk = dict(_RISK_SEED)
        if isinstance(book.get("risk"), dict):
            risk.update(book["risk"])
        seed["risk"] = risk
        return seed

    def _write_file(self, payload: Mapping[str, Any]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(payload, indent=1, allow_nan=False) + "\n")
        os.replace(tmp, self.path)

    def _save(self, state: Mapping[str, Any]) -> None:
        if self.section is None:
            payload: dict[str, Any] = dict(state)
        else:
            payload = self._load_file()
            payload[self.section] = dict(state)
        self._write_file(payload)

    def state(self) -> dict[str, Any]:
        """The raw state, read under the lock."""
        with self._locked():
            return self._load()

    # -- the Playbook v5 panel switch ---------------------------------------

    def panel_mode(self) -> bool:
        """True while the four-seat panel owns the real book's sessions.

        The flag lives at the top level of the state file, beside the
        books rather than inside any of them: it describes who may make
        the *real* account trade, and the loop, the API and the panel
        cycle all read the same switch.
        """
        with self._locked():
            return bool(self._load_file().get("panel_mode"))

    def set_panel_mode(self, enabled: bool) -> bool:
        """Persist the panel switch; returns the value now in force."""
        with self._locked():
            raw = self._load_file()
            raw["panel_mode"] = bool(enabled)
            self._write_file(raw)
        return bool(enabled)

    # -- operations ---------------------------------------------------------

    def deposit(self, amount: Any) -> dict[str, Any]:
        """Add fake money. Only $50 and $100 exist, by Jon's design."""
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise RequestError("a deposit must be $50 or $100")
        amount = float(amount)
        if amount not in DEPOSIT_AMOUNTS:
            raise RequestError("paper deposits are $50 or $100 at a time")
        with self._locked():
            state = self._load()
            state["cash"] = round(state["cash"] + amount, 2)
            state["deposits_total"] = round(state["deposits_total"] + amount, 2)
            # Fresh money is also the recovery path out of a drawdown halt:
            # it clears the halt and re-bases the peak on the topped-up total.
            post_total = state["cash"] + sum(
                float(p["shares"]) * float(p.get("last_price") or p["avg_cost"])
                for p in state["positions"].values()
            )
            if state["halted"]:
                state["halted"] = False
                state["peak_value"] = round(post_total, 2)
            elif state["peak_value"] is None or post_total > float(state["peak_value"]):
                state["peak_value"] = round(post_total, 2)
            self._save(state)
            return state

    def buy(
        self,
        ticker: str,
        amount_usd: float,
        price: float,
        reason: str,
        *,
        stop_price: float | None = None,
        entry_vwap: float | None = None,
        entry_at: str | None = None,
    ) -> dict[str, Any]:
        """Buy ``amount_usd`` worth of ``ticker`` at ``price``; returns the trade.

        Every fill also stamps the position with its Playbook v2 entry
        metadata — entry price and time, the VWAP that justified the entry,
        the stop (that VWAP, or 1% below entry when no sane VWAP was
        given) and the per-share risk between them — because the code exits
        and the R multiples are computed from those numbers, never from a
        model's memory. Adding to a position re-stamps it from the new
        fill: the newest trade leg is the one the exits manage.
        """
        ticker = ticker.strip().upper()
        if not math.isfinite(amount_usd) or amount_usd <= 0:
            raise RequestError("a buy needs an amount above zero")
        if not math.isfinite(price) or price <= 0:
            raise RequestError(f"no usable price for {ticker}")
        shares = _round_shares(amount_usd / price)
        if shares <= 0:
            raise RequestError(f"${amount_usd:g} buys no shares of {ticker} at {price:g}")
        if stop_price is None or not math.isfinite(stop_price) or stop_price >= price:
            stop_price = round(price * 0.99, 4)
        else:
            stop_price = round(stop_price, 4)
        risk_per_share = round(price - stop_price, 4)
        if risk_per_share <= 0:  # rounding ate the gap on a very cheap stock
            risk_per_share = round(price * 0.01, 4)
            stop_price = round(price - risk_per_share, 4)
        with self._locked():
            state = self._load()
            if amount_usd > state["cash"] + 1e-9:
                raise RequestError(
                    f"not enough cash: ${amount_usd:,.2f} wanted, ${state['cash']:,.2f} held"
                )
            pos = state["positions"].get(ticker, {"shares": 0.0, "avg_cost": 0.0})
            total_shares = _round_shares(pos["shares"] + shares)
            avg_cost = (pos["shares"] * pos["avg_cost"] + shares * price) / total_shares
            state["positions"][ticker] = {
                "shares": total_shares,
                "avg_cost": round(avg_cost, 4),
                "last_price": round(price, 4),
                "entry_at": entry_at or now_et().isoformat(timespec="seconds"),
                "entry_price": round(price, 4),
                "entry_vwap": round(entry_vwap, 4) if entry_vwap is not None else None,
                "stop_price": stop_price,
                "risk_per_share": risk_per_share,
            }
            state["cash"] = round(state["cash"] - amount_usd, 2)
            trade = self._record(state, "buy", ticker, shares, price, round(amount_usd, 2), reason)
            self._save(state)
            return trade

    def sell(self, ticker: str, shares: float | str, price: float, reason: str) -> dict[str, Any]:
        """Sell ``shares`` of ``ticker`` (or ``"all"``) at ``price``; returns the trade."""
        ticker = ticker.strip().upper()
        if not math.isfinite(price) or price <= 0:
            raise RequestError(f"no usable price for {ticker}")
        with self._locked():
            state = self._load()
            pos = state["positions"].get(ticker)
            if pos is None:
                raise RequestError(f"the account holds no {ticker} to sell")
            held = float(pos["shares"])
            if shares == "all":
                count = held
            elif isinstance(shares, (int, float)) and not isinstance(shares, bool):
                count = _round_shares(float(shares))
            else:
                raise RequestError("shares to sell must be a number or 'all'")
            if not math.isfinite(count) or count <= 0:
                raise RequestError("a sell needs a share count above zero")
            if count > held + 1e-9:
                raise RequestError(f"only {held:g} shares of {ticker} are held")
            count = min(count, held)
            proceeds = round(count * price, 2)
            # A sell fill closes shares: its realized P/L against the
            # position's average cost is what the scorecard's win rate
            # counts (Playbook v4).
            state["closed"].append(
                {
                    "at": now_et().isoformat(timespec="seconds"),
                    "ticker": ticker,
                    "pnl": round(proceeds - count * float(pos["avg_cost"]), 2),
                }
            )
            remaining = _round_shares(held - count)
            if remaining <= 0:
                del state["positions"][ticker]
            else:
                pos["shares"] = remaining
                pos["last_price"] = round(price, 4)
            state["cash"] = round(state["cash"] + proceeds, 2)
            trade = self._record(state, "sell", ticker, count, price, proceeds, reason)
            self._save(state)
            return trade

    def _record(
        self,
        state: dict[str, Any],
        action: str,
        ticker: str,
        shares: float,
        price: float,
        amount: float,
        reason: str,
    ) -> dict[str, Any]:
        trade = {
            "id": uuid.uuid4().hex,
            "at": now_et().isoformat(timespec="seconds"),
            "action": action,
            "ticker": ticker,
            "shares": shares,
            "price": round(price, 4),
            "amount": amount,
            "reason": reason,
        }
        state["trades"].append(trade)
        return trade

    def record_session(
        self,
        note: str,
        trades_made: int,
        *,
        qualified: list[str] | None = None,
        code_exits: list[dict[str, Any]] | None = None,
        vetoed: list[str] | None = None,
        panel: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Remember the newest session for the app's account screen.

        The stored record also keeps which tickers the system's gates
        qualified, which would-be candidates the earnings veto blocked,
        and which code exits fired; the app contract only ever sees
        ``{at, note, trades_made}``, which is what this returns and
        what :meth:`snapshot` projects. A Playbook v5 panel session
        also stores its ``panel`` record — the four seats' votes and
        the consensus outcome per decision — under the same rule: kept
        in the file, never projected to the app.
        """
        session: dict[str, Any] = {
            "at": now_et().isoformat(timespec="seconds"),
            "note": note,
            "trades_made": trades_made,
        }
        if qualified is not None:
            session["qualified"] = list(qualified)
        if vetoed is not None:
            session["vetoed"] = list(vetoed)
        if code_exits is not None:
            session["code_exits"] = [dict(e) for e in code_exits]
        if panel is not None:
            session["panel"] = {
                "votes": [dict(v) for v in panel.get("votes", [])],
                "outcomes": [dict(o) for o in panel.get("outcomes", [])],
                "evaluated": bool(panel.get("evaluated", False)),
            }
        with self._locked():
            state = self._load()
            state["last_session"] = session
            self._save(state)
        return {key: session[key] for key in ("at", "note", "trades_made")}

    # -- the Playbook v2 risk bookkeeping -----------------------------------

    def _roll_day_locked(self, state: dict[str, Any], total_value: float, now: datetime) -> bool:
        """Roll the per-day risk counters if ``now`` starts a new Eastern day.

        Also maintains the peak: the day's start value is fixed at the
        first valuation of the day, and the peak only ever rises here
        (a deposit re-bases it — see :meth:`deposit`). Returns True when
        anything changed and the state should be saved.
        """
        risk = state["risk"]
        today = now.astimezone(ET).date().isoformat()
        changed = False
        if risk["day"] != today:
            risk.update(
                day=today,
                day_start_value=round(total_value, 2),
                buys_today=0,
                buys_blocked=False,
                stopped_out=[],
                flattened_day=None,
            )
            changed = True
        elif risk["day_start_value"] is None:
            risk["day_start_value"] = round(total_value, 2)
            changed = True
        if state["peak_value"] is None or total_value > float(state["peak_value"]):
            state["peak_value"] = round(total_value, 2)
            changed = True
        return changed

    def note_buy(self) -> None:
        """Count one filled buy against the day's limit of new buys."""
        with self._locked():
            state = self._load()
            state["risk"]["buys_today"] = int(state["risk"]["buys_today"]) + 1
            self._save(state)

    def note_stop_out(self, ticker: str) -> None:
        """Ban a ticker from being re-bought today (it was stopped out)."""
        with self._locked():
            state = self._load()
            stopped = state["risk"]["stopped_out"]
            if ticker not in stopped:
                stopped.append(ticker)
                self._save(state)

    def block_buys_today(self) -> None:
        """Latch the -2% daily loss breaker: no new buys for the rest of the day."""
        with self._locked():
            state = self._load()
            if not state["risk"]["buys_blocked"]:
                state["risk"]["buys_blocked"] = True
                self._save(state)

    def set_halted(self) -> None:
        """Latch the -20% drawdown halt; only a deposit clears it."""
        with self._locked():
            state = self._load()
            if not state["halted"]:
                state["halted"] = True
                self._save(state)

    def mark_flattened(self, now: datetime | None = None) -> None:
        """Remember the end-of-day flatten ran today, so the loop runs it once."""
        with self._locked():
            state = self._load()
            state["risk"]["flattened_day"] = (now or now_et()).astimezone(ET).date().isoformat()
            self._save(state)

    def backfill_metadata(self, now: datetime) -> list[str]:
        """Give pre-v2 positions entry metadata derived from their average cost.

        Positions opened before Playbook v2 (the live account's SPY and
        TSLA) carry no entry/stop/risk numbers. Rather than guess a real
        entry, the first v2 session adopts them at their average cost
        with a 1% stop, stamped as entered *now* so the 90-minute time
        stop cannot fire on their age. Returns the tickers backfilled.
        """
        filled: list[str] = []
        with self._locked():
            state = self._load()
            for ticker, pos in sorted(state["positions"].items()):
                if pos.get("entry_price") is not None:
                    continue
                avg = float(pos["avg_cost"])
                pos.update(
                    entry_at=now.astimezone(ET).isoformat(timespec="seconds"),
                    entry_price=round(avg, 4),
                    entry_vwap=None,
                    stop_price=round(avg * 0.99, 4),
                    risk_per_share=round(avg * 0.01, 4),
                )
                filled.append(ticker)
            if filled:
                self._save(state)
        return filled

    def update_stop(self, ticker: str, stop_price: float) -> bool:
        """Raise a position's stop to ``stop_price``; never lower it.

        The runner profile's trailing ratchet (Playbook v4) is the only
        caller: once a trade has earned the right to a higher stop, the
        new stop is written to the book so sessions, the guardian and the
        flatten all judge the position against the same number. Returns
        True when the stop actually moved.
        """
        ticker = ticker.strip().upper()
        with self._locked():
            state = self._load()
            pos = state["positions"].get(ticker)
            if pos is None or pos.get("stop_price") is None:
                return False
            if stop_price <= float(pos["stop_price"]):
                return False
            pos["stop_price"] = round(float(stop_price), 4)
            self._save(state)
            return True

    def update_peak(self, ticker: str, peak_price: float) -> bool:
        """Record a position's highest price since entry; never lower it.

        The crypto altcoins' trailing slide stop (Playbook v6) judges a
        position against the best price it has seen, so every exit
        evaluation persists that peak here — the same raise-only rule
        as :meth:`update_stop`. Returns True when the peak moved.
        """
        ticker = ticker.strip().upper()
        with self._locked():
            state = self._load()
            pos = state["positions"].get(ticker)
            if pos is None:
                return False
            current = pos.get("peak_price")
            if current is not None and peak_price <= float(current):
                return False
            pos["peak_price"] = round(float(peak_price), 4)
            self._save(state)
            return True

    def positions_detail(self) -> dict[str, dict[str, Any]]:
        """The raw positions, entry metadata and all, as stored."""
        return {t: dict(p) for t, p in self.state()["positions"].items()}

    # -- the Playbook v3 race: real vs signals-only vs SPY buy-and-hold -----

    def race_state(self) -> dict[str, Any] | None:
        """The race bookkeeping, or None when the race has not started."""
        race = self.state().get("race")
        return dict(race) if isinstance(race, dict) and race.get("start_date") else None

    def ensure_race(self, start_value: float, spy_price: float | None, now: datetime) -> bool:
        """Start the three-way race, flat, from the real account's value.

        The shadow book is seeded with ``start_value`` in cash and the SPY
        line buys ``start_value`` worth of SPY at ``spy_price``, so all
        three lines start from the same number on the same day. Runs at
        most once; without a usable SPY price the start is deferred to
        the next run rather than faked. Returns True when it started.
        """
        if spy_price is None or not math.isfinite(spy_price) or spy_price <= 0:
            return False
        if not math.isfinite(start_value) or start_value < 0:
            return False
        with self._locked():
            state = self._load()
            race = state.get("race")
            if isinstance(race, dict) and race.get("start_date"):
                return False
            shadow = _seed()
            shadow["cash"] = round(start_value, 2)
            shadow["deposits_total"] = round(start_value, 2)
            state["shadow"] = shadow
            state["race"] = {
                "start_date": now.astimezone(ET).date().isoformat(),
                "start_value": round(start_value, 2),
                "deposits": 0.0,  # deposits mirrored in since the start
                "spy_shares": round(start_value / spy_price, 6),
                "spy_cost": round(start_value, 2),
                "session_days": [],
            }
            self._save(state)
            return True

    def ensure_variants(self, start_value: float, now: datetime) -> list[str]:
        """Seed any Playbook v4 challenger book that has not started yet.

        Each challenger starts flat with ``start_value`` in virtual cash
        — the real account's total value at the first v4 touch, the same
        starting-line rule the race itself used — and its start date and
        return base are recorded in the race bookkeeping. Runs at most
        once per challenger; a no-op before the race starts. Returns the
        names seeded by this call.
        """
        if not math.isfinite(start_value) or start_value < 0:
            return []
        seeded: list[str] = []
        with self._locked():
            state = self._load()
            race = state.get("race")
            if not isinstance(race, dict) or not race.get("start_date"):
                return []
            variants = race.setdefault("variants", {})
            for name in CHALLENGERS:
                if name in variants:
                    continue
                book = _seed()
                book["cash"] = round(start_value, 2)
                book["deposits_total"] = round(start_value, 2)
                state[variant_section(name)] = book
                variants[name] = {
                    "started_date": now.astimezone(ET).date().isoformat(),
                    "base": round(start_value, 2),
                }
                seeded.append(name)
            if seeded:
                self._save(state)
            return seeded

    def ensure_crypto(self, now: datetime) -> bool:
        """Seed the Playbook v6 crypto challenger book, once, at $75.

        Unlike the v4 challengers — seeded at the real account's value —
        the crypto book's stake is fixed by Jon's split-the-pot order:
        :data:`CRYPTO_SEED` in virtual cash, half of the $150 the lab
        started with, with the same amount recorded as its return base
        and a half mirror fraction for later deposits (see
        :meth:`mirror_deposit`). A no-op before the race starts and
        after the book exists. Returns True when it seeded.
        """
        with self._locked():
            state = self._load()
            race = state.get("race")
            if not isinstance(race, dict) or not race.get("start_date"):
                return False
            variants = race.setdefault("variants", {})
            if CRYPTO_NAME in variants:
                return False
            book = _seed()
            book["cash"] = CRYPTO_SEED
            book["deposits_total"] = CRYPTO_SEED
            state[CRYPTO_SECTION] = book
            variants[CRYPTO_NAME] = {
                "started_date": now.astimezone(ET).date().isoformat(),
                "base": CRYPTO_SEED,
                "mirror_fraction": CRYPTO_MIRROR_FRACTION,
            }
            self._save(state)
            return True

    def mirror_deposit(self, amount: float, spy_price: float | None) -> None:
        """Mirror a real deposit into the shadow book and the SPY line.

        The shadow gets the same virtual cash; the SPY line buys the
        same dollars of SPY at the day's price. A no-op before the race
        starts (that deposit is inside the race's starting value). Every
        started Playbook v4 challenger book is mirrored too, and its
        return base grows by the same amount, so no line is diluted or
        flattered by money arriving mid-race. The Playbook v6 crypto
        book is the one exception: its race entry carries a
        ``mirror_fraction`` (a half), and it receives — and its base
        grows by — only that fraction of each deposit, per Jon's
        split-the-pot order.
        """
        with self._locked():
            state = self._load()
            race = state.get("race")
            if not isinstance(race, dict) or not race.get("start_date"):
                return
            shadow = state.get("shadow")
            if not isinstance(shadow, dict) or "cash" not in shadow:
                shadow = _seed()
            shadow["cash"] = round(float(shadow["cash"]) + amount, 2)
            shadow["deposits_total"] = round(float(shadow["deposits_total"]) + amount, 2)
            state["shadow"] = shadow
            for name, info in (race.get("variants") or {}).items():
                book = state.get(variant_section(name))
                if not isinstance(book, dict) or "cash" not in book:
                    continue
                fraction = float(info.get("mirror_fraction") or 1.0)
                book["cash"] = round(float(book["cash"]) + amount * fraction, 2)
                book["deposits_total"] = round(float(book["deposits_total"]) + amount * fraction, 2)
                info["base"] = round(float(info.get("base") or 0.0) + amount * fraction, 2)
            race["deposits"] = round(float(race.get("deposits") or 0.0) + amount, 2)
            if spy_price is not None and math.isfinite(spy_price) and spy_price > 0:
                race["spy_shares"] = round(
                    float(race.get("spy_shares") or 0.0) + amount / spy_price, 6
                )
                race["spy_cost"] = round(float(race.get("spy_cost") or 0.0) + amount, 2)
            self._save(state)

    def note_race_day(self, now: datetime) -> None:
        """Count ``now``'s Eastern date as a race session day, once."""
        day = now.astimezone(ET).date().isoformat()
        with self._locked():
            state = self._load()
            race = state.get("race")
            if not isinstance(race, dict) or not race.get("start_date"):
                return
            days = race.setdefault("session_days", [])
            if day not in days:
                days.append(day)
                self._save(state)

    @staticmethod
    def _max_drawdown(history: list[float]) -> float:
        """The worst peak-to-trough fall in a value series, as a fraction."""
        peak = 0.0
        worst = 0.0
        for value in history:
            peak = max(peak, float(value))
            if peak > 0:
                worst = max(worst, (peak - float(value)) / peak)
        return round(worst, 4)

    @staticmethod
    def _win_rate(closed: list[Mapping[str, Any]]) -> float | None:
        """The share of closed trades that made money; None before any close."""
        if not closed:
            return None
        wins = sum(1 for c in closed if float(c.get("pnl") or 0.0) > 0)
        return round(wins / len(closed), 4)

    def _variant_line(
        self,
        name: str,
        book: PaperAccount,
        quotes: Mapping[str, float],
        base: float,
        *,
        started_date: str | None,
        eligible: bool,
    ) -> dict[str, Any]:
        """One scorecard variants entry: a book's lab report card."""
        state = book.state()
        value = float(book.snapshot(quotes)["total_value"])
        return {
            "name": name,
            "value": round(value, 2),
            "return_pct": round(value / base - 1.0, 4) if base > 0 else 0.0,
            "trades": len(state["trades"]),
            "win_rate": self._win_rate(state["closed"]),
            "max_drawdown_pct": self._max_drawdown([float(v) for v in state["value_history"]]),
            "started_date": started_date,
            "eligible": eligible,
        }

    def scorecard(self, quotes: Mapping[str, float]) -> dict[str, Any]:
        """The race as it stands: three lines, one starting line, % returns.

        Every line's return is measured against the same denominator —
        the starting value plus every deposit mirrored in since — so a
        deposit lifts all three lines' bases equally and the race stays
        fair. Before the race starts the lines read zero.

        Playbook v4 adds ``variants``: the same report card for the
        signals-only shadow (as ``champion``) and each challenger book —
        value and return against its own base (its seed plus the deposits
        mirrored in since it started), trade count, win rate, and max
        drawdown from its sampled value history. A challenger is
        ``eligible`` for promotion only once the race is at least
        :data:`PROMOTION_MIN_DAYS` trading days old *and* it is beating
        the champion shadow *and* its drawdown is no worse — and even
        then nothing promotes it but Jon.

        Playbook v6 appends the crypto book as one more variant, judged
        by the same eligibility rule against its own base — its $75
        seed plus the halved deposits mirrored in since.
        """
        race = self.race_state()
        if race is None:
            empty = {"value": 0.0, "return_pct": 0.0}
            return {
                "race_start_date": None,
                "trading_days": 0,
                "window_days": RACE_WINDOW_DAYS,
                "real": dict(empty),
                "shadow": dict(empty),
                "spy_hold": dict(empty),
                "variants": [],
            }
        base = float(race["start_value"]) + float(race.get("deposits") or 0.0)
        real_value = float(self.snapshot(quotes)["total_value"])
        shadow_value = float(self.shadow().snapshot(quotes)["total_value"])
        spy_price = quotes.get("SPY")
        if spy_price is not None:
            spy_value = float(race.get("spy_shares") or 0.0) * float(spy_price)
        else:  # no live SPY price: the line sits at what was paid for it
            spy_value = float(race.get("spy_cost") or 0.0)

        def line(value: float) -> dict[str, Any]:
            return {
                "value": round(value, 2),
                "return_pct": round(value / base - 1.0, 4) if base > 0 else 0.0,
            }

        trading_days = len(race.get("session_days") or [])
        champion = self._variant_line(
            "champion",
            self.shadow(),
            quotes,
            base,
            started_date=race["start_date"],
            eligible=False,  # the champion is the bar, not a candidate
        )
        variants = [champion]
        for name in CHALLENGERS:
            info = (race.get("variants") or {}).get(name) or {}
            variant_base = float(info.get("base") or 0.0)
            entry = self._variant_line(
                name,
                self.variant_book(name),
                quotes,
                variant_base,
                started_date=info.get("started_date"),
                eligible=False,
            )
            entry["eligible"] = bool(
                trading_days >= PROMOTION_MIN_DAYS
                and variant_base > 0
                and float(entry["return_pct"]) > float(champion["return_pct"])
                and float(entry["max_drawdown_pct"]) <= float(champion["max_drawdown_pct"])
            )
            variants.append(entry)

        crypto_info = (race.get("variants") or {}).get(CRYPTO_NAME)
        if isinstance(crypto_info, dict):
            crypto_base = float(crypto_info.get("base") or 0.0)
            crypto = self._variant_line(
                CRYPTO_NAME,
                self.crypto_book(),
                quotes,
                crypto_base,
                started_date=crypto_info.get("started_date"),
                eligible=False,
            )
            crypto["eligible"] = bool(
                trading_days >= PROMOTION_MIN_DAYS
                and crypto_base > 0
                and float(crypto["return_pct"]) > float(champion["return_pct"])
                and float(crypto["max_drawdown_pct"]) <= float(champion["max_drawdown_pct"])
            )
            variants.append(crypto)

        return {
            "race_start_date": race["start_date"],
            "trading_days": trading_days,
            "window_days": RACE_WINDOW_DAYS,
            "real": line(real_value),
            "shadow": line(shadow_value),
            "spy_hold": line(spy_value),
            "variants": variants,
        }

    # -- reads --------------------------------------------------------------

    def held_tickers(self) -> list[str]:
        return sorted(self.state()["positions"])

    def trades(self, limit: int = 50) -> list[dict[str, Any]]:
        """The trade log, newest first."""
        entries = self.state()["trades"]
        return [dict(t) for t in reversed(entries[-limit:])] if limit > 0 else []

    def snapshot(
        self,
        quotes: Mapping[str, float],
        next_session_at: str | None = None,
    ) -> dict[str, Any]:
        """The account as the app shows it, valued at ``quotes``.

        A position with no fresh quote is valued at its last known price,
        and any fresh quote becomes the new last known price.
        """
        with self._locked():
            state = self._load()
            positions = []
            positions_value = 0.0
            changed = False
            for ticker in sorted(state["positions"]):
                pos = state["positions"][ticker]
                price = quotes.get(ticker, pos.get("last_price"))
                if price is None:
                    price = pos["avg_cost"]
                price = float(price)
                if ticker in quotes and pos.get("last_price") != round(price, 4):
                    pos["last_price"] = round(price, 4)
                    changed = True
                shares = float(pos["shares"])
                cost = shares * float(pos["avg_cost"])
                value = shares * price
                pnl = value - cost
                positions.append(
                    {
                        "ticker": ticker,
                        "shares": shares,
                        "avg_cost": float(pos["avg_cost"]),
                        "price": round(price, 4),
                        "value": round(value, 2),
                        "pnl": round(pnl, 2),
                        "pnl_pct": round(pnl / cost, 4) if cost else 0.0,
                    }
                )
                positions_value += value
            cash = round(float(state["cash"]), 2)
            total_value = round(cash + positions_value, 2)
            # Section books (the shadow, the lab) sample their value at
            # every touch — a session, a guardian tick, a scorecard read —
            # so the scorecard can draw each variant's peak-to-trough
            # drawdown (Playbook v4). The real book is not sampled.
            if self.section is not None:
                history = state["value_history"]
                history.append(total_value)
                del history[:-VALUE_HISTORY_CAP]
                changed = True
            # Every snapshot maintains the risk bookkeeping: the first
            # valuation of a day fixes its start value, and the peak
            # tracks the high water mark the drawdown breakers read.
            if self._roll_day_locked(state, total_value, now_et()):
                changed = True
            if changed:
                self._save(state)
        last = state["last_session"]
        if last is not None:
            # The stored record may carry Playbook v2 extras (qualified
            # candidates, code exits); the app contract is these three.
            last = {key: last[key] for key in ("at", "note", "trades_made")}
        return {
            "cash": cash,
            "deposits_total": round(float(state["deposits_total"]), 2),
            "positions": positions,
            "positions_value": round(positions_value, 2),
            "total_value": total_value,
            "total_pnl": round(total_value - float(state["deposits_total"]), 2),
            "updated_at": now_et().isoformat(timespec="seconds"),
            "next_session_at": next_session_at,
            "last_session": last,
            "watchlist": list(WATCHLIST),
        }


# -- live quotes ------------------------------------------------------------


def _fi(info: Any, name: str) -> float | None:
    """One fast-info field as a float, or None when yfinance won't say.

    yfinance's fast info varies by version — attribute on some, mapping on
    others, and any single field can be missing or raise — so every field
    is fetched defensively.
    """
    try:
        value = getattr(info, name, None)
        if value is None and isinstance(info, Mapping):
            value = info.get(name)
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def _fast_info(ticker: str) -> dict[str, float | None]:
    """Latest price and the day's shape from yfinance's fast info."""
    import yfinance as yf

    info = yf.Ticker(ticker).fast_info
    return {
        "price": _fi(info, "last_price"),
        "prev_close": _fi(info, "previous_close"),
        "day_open": _fi(info, "open"),
        "day_high": _fi(info, "day_high"),
        "day_low": _fi(info, "day_low"),
    }


def _daily_closes(ticker: str) -> list[float]:
    """Recent daily closes from the data layer, oldest first."""
    from trader.data import load_ticker

    bars = load_ticker(ticker, source="yahoo")
    return [float(c) for c in bars["close"]]


def get_quote_details(
    tickers: list[str],
    *,
    fast_info: Any = None,
    daily_closes: Any = None,
) -> dict[str, dict[str, float | None]]:
    """Live quotes: ``{ticker: {"price": ..., "change_pct": ..., ...}}``.

    Each entry carries the price, ``change_pct`` (the day move against the
    previous close, as a fraction) and the intraday fields ``day_open``,
    ``day_high``, ``day_low`` and ``range_pos`` — where the price sits in
    the day's range, 0 at the low and 1 at the high. The fast intraday
    price wins; the last daily close is the fallback, and a ticker priced
    from the fallback gets None for the intraday fields: they describe a
    live day, not a stale close. A ticker whose price cannot be found at
    all is left out rather than guessed. Never raises: one bad ticker must
    not sink the whole snapshot.
    """
    fast_info = fast_info or _fast_info
    daily_closes = daily_closes or _daily_closes
    out: dict[str, dict[str, float | None]] = {}
    for raw in tickers:
        ticker = raw.strip().upper()
        if ticker in out:
            continue
        price: float | None = None
        prev: float | None = None
        day_open: float | None = None
        day_high: float | None = None
        day_low: float | None = None
        try:
            info = fast_info(ticker)
            price, prev = info.get("price"), info.get("prev_close")
            if price is not None:
                day_open = info.get("day_open")
                day_high = info.get("day_high")
                day_low = info.get("day_low")
        except Exception:
            price = prev = None
        if price is None:
            try:
                closes = daily_closes(ticker)
                if closes:
                    price = closes[-1]
                    prev = closes[-2] if len(closes) > 1 else prev
            except Exception:
                price = None
        if price is None or not math.isfinite(price) or price <= 0:
            continue
        change = price / prev - 1 if prev else None
        range_pos: float | None = None
        if day_high is not None and day_low is not None and day_high > day_low:
            range_pos = round(min(1.0, max(0.0, (price - day_low) / (day_high - day_low))), 4)
        out[ticker] = {
            "price": float(price),
            "change_pct": change,
            "day_open": float(day_open) if day_open else None,
            "day_high": float(day_high) if day_high else None,
            "day_low": float(day_low) if day_low else None,
            "range_pos": range_pos,
        }
    return out


def get_quotes(tickers: list[str], **kwargs: Any) -> dict[str, float]:
    """Just the prices from :func:`get_quote_details`."""
    return prices_from_details(get_quote_details(tickers, **kwargs))


def prices_from_details(
    details: Mapping[str, Mapping[str, float | None]],
) -> dict[str, float]:
    """Flatten quote details to ``{ticker: price}``, dropping the priceless."""
    out: dict[str, float] = {}
    for ticker, detail in details.items():
        price = detail.get("price")
        if price is not None:
            out[ticker] = price
    return out
