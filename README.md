# trader-1

An honest backtesting harness: stage 0 of the trading bot plan. It runs a strategy on past
daily prices, charges realistic trading costs, and scores it against plain buy-and-hold, with
the guard rails that stop you fooling yourself built in.

**No money is at risk here.** This repo has no broker connection and places no orders, real
or paper. That comes much later, and only after a strategy passes these tests.

[![CI](https://github.com/Jondude1/trader-1/actions/workflows/ci.yml/badge.svg)](https://github.com/Jondude1/trader-1/actions/workflows/ci.yml)
[![Real-data backtest](https://github.com/Jondude1/trader-1/actions/workflows/real-data.yml/badge.svg)](https://github.com/Jondude1/trader-1/actions/workflows/real-data.yml)

## What it does

| Guard rail | How it's enforced |
| --- | --- |
| No look-ahead | A weight decided at a day's close only trades at the **next open**; the engine applies the shift, not the strategy. `assert_causal` proves a strategy never reads future bars, and every built-in strategy is tested with it. |
| Every cost counted | Each trade pays half the bid-ask spread, slippage, commission and any per-order fee. Every run is repeated at **double costs**. |
| A fair benchmark | Buy-and-hold runs through the same engine, same costs, same days. The test suite checks the engine reproduces a closed-form buy-and-hold to 11 significant digits. |
| Locked test period | `research/splits.json` fixes train, validation and test dates. The CLI refuses to touch the test period without `--final` and warns every time after the first. |
| Walk-forward | Settings are picked on a rolling training window and scored on the next window the picker never saw; the unseen windows are stitched into one result. |
| Every attempt counted | Every run is appended to `research/log.jsonl`. The trial count feeds the **Deflated Sharpe Ratio**: the chance a result's true Sharpe is above zero once the luck of trying many variants is
allowed for. |

## Quick start

Needs Python 3.11 or newer.

```bash
git clone https://github.com/Jondude1/trader-1.git
cd trader-1
python -m venv .venv && source .venv/bin/activate
pip install -e ".[yahoo,dev]"

trader fetch SPY TLT GLD                 # free daily prices from Yahoo, cached in data/
trader selfcheck --tickers SPY TLT GLD   # the stage 0 gate on real data
trader backtest --tickers SPY --strategy sma_trend --param lookback=200 \
  --note "trend should cut drawdowns"
```

`backtest` prints a scorecard. This is the 200-day trend rule on SPY over the research
period (Feb 1993 to Dec 2019, Yahoo prices, from the first real-data CI run):

```
                            sma_trend   sma_trend @2x costs   buy-and-hold
Yearly growth (CAGR)             7.2%                  7.0%           9.7%
Volatility (yearly)             11.9%                 11.9%          18.1%
Sharpe                           0.65                  0.63           0.60
Max drawdown                   -28.0%                -28.9%         -55.2%
Orders                            179                   179              1
Costs paid ($)                 15,073                29,188             30

At double costs it beats buy-and-hold on: sharpe, sortino, max drawdown, calmar, volatility (yearly).
Doubling costs takes 0.21 points a year off its growth.
```

It grew more slowly than holding SPY but roughly halved the worst drawdown. That is one
variant on one ticker, on data a published rule was already known to fit, so it is an
example of the output, not evidence of an edge.

## Commands

| Command | What it does |
| --- | --- |
| `trader fetch SPY QQQ [--source yahoo\|stooq]` | Download full daily history and cache it in `data/cache/`. |
| `trader backtest --tickers SPY --strategy sma_trend --param lookback=200` | Run a strategy vs buy-and-hold at 1x and 2x costs. `--out runs/x` saves equity curves, trades and a summary. |
| `trader walkforward --tickers SPY --grid lookback=100,150,200` | Choose settings on past windows, score on unseen ones (`--train-years 5 --test-years 1` by default). |
| `trader selfcheck --tickers SPY` | Check the engine reproduces buy-and-hold exactly on this data, and that no built-in strategy peeks at the future. |
| `trader log` | Every run so far, how many distinct variants you've tried, and how often the test period was used. |
| `trader strategies` | List the built-in strategies. |
| `trader export --out results/latest.json` | Run the published examples in `research/dashboard.json` and write the results file the phone app reads. Not logged. |
| `trader serve [--host 127.0.0.1] [--port 8770]` | Serve backtests to the phone app (JSON API). App runs are logged like any other. |
| `trader paper status` | Print the paper account (fake money, Playbook v2 trading) at live prices. |
| `trader paper scorecard` | Print the race: Hermes vs the signals-only shadow vs SPY buy-and-hold, plus the v4 lab's per-variant report cards. |
| `trader paper session` | Run one Playbook v2 session on the paper account now. |
| `trader paper flatten` | Sell every paper position now — the 15:55 close-out, run by hand. |
| `trader paper loop` | Run paper sessions every 30 minutes while the market is open (9:30–16:00 ET), Mon–Fri, forever; flattens at 15:55. |

Useful options on `backtest` and `walkforward`:

- `--split research` (default) uses train plus validation. `train`, `validation`, `test` and
  `all` are the others; `test` and `all` need `--final`.
- `--start` / `--end` narrow the period, but can't stretch past the chosen split.
- Costs: `--half-spread-bps 1 --slippage-bps 2 --commission-bps 0 --fee-per-order 0` are the
  defaults, reasonable for liquid ETFs. Raise them for small stocks or crypto.
- `--cash-rate 0.04` earns interest on idle cash. `--capital 100000` sets the start.
- `--source csv --data-dir mydata` reads `mydata/<TICKER>.csv` (any CSV with date, open,
  high, low, close, volume columns, e.g. a broker export).
- `--no-log` skips the research log. Use it only for runs that aren't a new idea, like CI.

## The phone app

`android/` holds **Trader-1**, an Android app for reading results and starting new runs. It
never moves money: there's no deposit, broker or live-trading code in it, and the starting
amount on its form only sizes the simulation.

- **Results**: every weekday evening the Real-data workflow runs `trader export` on fresh
  prices and publishes `latest.json` (plus 60 days of history) to the `results` branch. The
  app reads it from GitHub with no account and keeps a copy for offline use.
- **New run**: the app asks `trader serve` on your own machine to run a backtest or
  walk-forward on the research, training or validation period. The test period is never
  offered. Each app run goes into the research log (marked `via: app`), so it counts toward
  the deflated Sharpe like any terminal run.
- **Updates**: each push to `main` that touches `android/` builds a signed APK and publishes it
  as the newest GitHub Release. The app checks on its own and installs it in two taps. The
  signing key in `android/keystore/` must never change, or phones refuse the update.

On Nexus the service runs as the `trader` systemd user service on port 8772, with no
`TRADER_API_TOKEN` — it is only reachable on the home network and over Tailscale:

```ini
# ~/.config/systemd/user/trader.service
[Unit]
Description=trader-1 backtest service
[Service]
WorkingDirectory=%h/trader-1
ExecStart=%h/trader-1/.venv/bin/trader serve --host 0.0.0.0 --port 8772
Restart=on-failure
[Install]
WantedBy=default.target
```

`systemctl --user enable --now trader`, then commit `research/log.jsonl` from that machine now
and then so the log on GitHub stays complete.

The app connects to it automatically — no address or token to type. It probes Nexus's
Tailscale address first, then its home-network address, and remembers whichever answered.
Settings → Test connection checks it. To run the service somewhere else instead, Settings →
Advanced allows a manual address/token override (port 8770 is added if you leave it out);
"Use automatic instead" clears it.

## The paper account — Playbook v2

The app's home is a **paper account**: fake money, live market, and a systematic
day-trading playbook, so Jon can watch what a disciplined system would do with his
money. There is no broker and no real order anywhere; a trade is an entry in a JSON
file, filled at the current quote (minus slippage since Playbook v3, below).

Playbook v2 replaced free-form AI trading with code, on the evidence: in the
exchange-verified Alpha Arena the capital-preservation mode crushed the aggressive
ones and most LLM traders lost money; controlled benchmarks (FINSABER, rta-bench)
find no LLM alpha and simple trend rules beating free-form LLM trading; the
documented intraday pattern that holds up is Zarattini-style noise-area momentum;
and blow-ups come from oversizing, missing stops, re-entering losers and
overtrading. So the system trades, and Hermes — the house AI on Athena — only
ranks what the system qualifies.

- Jon adds fake money from the app, **$50 or $100 at a time** (`POST /api/v1/paper/deposit`).
  Those are the only two amounts.
- Sessions run **every 30 minutes while the market is open (9:30–16:00 Eastern,
  Monday to Friday)** from the loop, and whenever Jon taps "act now" in the app
  (`POST /api/v1/paper/act`). Each session runs the same fixed order:
  1. **Signals (code).** For each watchlist ticker: today's VWAP, the noise band
     (how far price normally strays from the open by this time of day, averaged
     over the last 14 sessions of 30-minute bars, cached once a day), relative
     strength against SPY, and relative volume against the 20-day average,
     scaled by how much of the session has elapsed.
  2. **Qualification (code).** A ticker may be bought only if its price is above
     its noise band *and* above its VWAP, it ranks top-3 in relative strength,
     its RVOL is at least 1.0, and it is past 10:00 ET. Missing data is a veto,
     never a crash.
  3. **Code exits (code).** Before Hermes is asked anything, every held position
     is checked: price at or below its stop → sold; entered above VWAP and now
     below it → sold; price at entry + 2R → sold; held 90 minutes without
     reaching +1R → sold. Each exit is logged with its mechanical reason.
  4. **Hermes ranks.** Hermes sees the qualified candidates, each position's
     entry, stop and current R multiple, and the day's risk state. It may buy
     only from the qualified list (any other buy is rejected by the runner),
     sell any held position, or veto everything. Its amounts are caps, never
     sizes. If Hermes is unreachable, the session quietly makes no new trades
     and its note says why — the code exits above still ran.
- **Sizing (code).** Each fill risks 1% of the account's total value — 0.5% once
  the drawdown from the account's peak reaches 10%. Shares = risk budget ÷
  (entry − stop), where the stop is the VWAP at entry. Further caps: a position
  is at most 25% of the account, at most 50% of the account is invested, at most
  the cash on hand, at most 2 positions at once, at most 3 new buys a day, at
  most 5 Hermes trades a session.
- **Circuit breakers (code).** Day P/L at −2% → no new buys for the rest of the
  day (exits and sells continue). At −3% → everything is flattened immediately
  and the day is over. A ticker sold by the stop-loss or the −3% flatten cannot
  be re-bought that day. A 20% drawdown from the account's all-time peak halts
  trading entirely — sessions become no-ops saying so — until a fresh deposit
  restarts it (the deposit also re-bases the peak). At **15:55 ET the loop
  flattens everything, code-only** (`trader paper flatten` does the same by
  hand); nothing is ever held overnight. Positions opened before v2 are adopted
  at the first v2 session with entry metadata derived from their average cost.
- Every session record stores which tickers qualified and which code exits
  fired; the app's session summary still shows just the note and the trade
  count, so breaker and halt state reaches Jon through the note's own words.

### Playbook v3: the guardian, honest fills, and a fair race

v3 keeps the v2 playbook and fixes its four known gaps:

- **The guardian.** Code exits used to be evaluated only at the half-hour
  sessions, so a stop could sit breached for up to 30 minutes. Now, while
  the market is open and any position is open, the loop also wakes every
  **5 minutes** and re-runs the same exit evaluation (stop-loss, VWAP loss,
  +2R target, 90-minute time stop, and the −3% daily-loss flatten) — code
  only, no Hermes call, no session record; the exits land in the trade log
  with their usual mechanical reasons.
- **Slippage.** Fills used to print at the quote, which flatters every
  result. Now a buy fills at quote × (1 + c) and a sell at quote × (1 − c)
  with **c = 5 basis points** per side by default (`TRADER_SLIPPAGE_BPS`
  overrides it; 0 disables). Decisions are still judged against the quote;
  the trade log records the worse price actually paid, and average cost and
  P/L follow from it.
- **The earnings veto.** A ticker reporting earnings today cannot qualify
  that day — an earnings print is a coin flip, not momentum. The check is
  yfinance's calendar, cached per ticker per day alongside the noise bands;
  a failed fetch fails open (no veto), and the session record names the
  vetoed tickers next to the qualified ones.
- **The scorecard.** A 60-trading-day, three-way race, all starting flat
  from the real account's value on the day the race begins: (1) the real
  account, Hermes ranking; (2) a **signals-only shadow account** in the
  same state file that takes the top qualified candidate at every session
  under identical gates, sizing and exits, with no Hermes at all; and
  (3) a **SPY buy-and-hold line**. Every deposit is mirrored into the
  shadow as virtual cash and into the SPY line at that day's price, and
  every line's return is measured against the same base (the start value
  plus mirrored deposits), so the race stays fair as money is added. Its
  point is the question the published hybrid studies ask: does the Hermes
  layer add anything over the signals alone — and does either beat just
  holding SPY? `GET /api/v1/paper/scorecard` (or `trader paper scorecard`)
  reports the day count and the three lines; the app's Paper tab shows
  them in a Scorecard card when the endpoint answers.

- The account lives in `paper/state.json` (git-ignored), shared between the API service
  and the loop under a file lock. `trader paper status` prints it at live prices;
  `trader paper session` runs one session at the terminal.
- Hermes's address, model and key are read at call time from
  `~/Projects/Anzu-1/obelisk/hermes_config.json` on Nexus (override the path with
  `TRADER_HERMES_CONFIG`); the key never enters this repo.

### Playbook v4: the experiment lab

v4 asks the obvious next question — are the champion's numbers the right
numbers? — and answers it the same way v3 answered the Hermes question:
with parallel books and a fair race, not with opinions. The trading
parameters now live in one place (`trader/profiles.py`); the **champion**
profile is exactly the v2/v3 set (14-day band, RVOL ≥ 1, top-3 RS, 1%
risk, +2R target, 90-minute time stop, 10:00 entries) and still drives
the real account and the signals-only shadow. Four **challenger** books
run alongside it in the same state file, seeded flat from the real
account's value at the first v4 touch and deposit-mirrored like the
shadow, each changing exactly one idea:

- **`tight`** — RVOL ≥ 1.5 and only the top-1 RS name. *Fewer, better entries.*
- **`loose`** — a 7-day noise band, RVOL ≥ 0.8, top-5 RS. *The champion's
  gates are too strict and miss good moves.*
- **`runner`** — no fixed profit target; the stop trails instead
  (breakeven at +1R, +1R at +2R, never down). *The +2R cap cuts the best
  trades short.*
- **`fast`** — entries from 09:45 and a 60-minute time stop. *The early
  tape and quicker verdicts are where the money is.*

Every challenger runs a mechanical session after each real session —
signals computed once, gates applied per profile — and obeys the same
sizing caps, breakers, code exits, 5-minute guardian and 15:55 flatten
as the champion, with its own parameters where they differ. None of them
calls Hermes, and none can touch the real book. The scorecard gains a
`variants` array (the v3 lines are unchanged): per book, value and
return against its own base, trade count, win rate over closed trades,
and max drawdown from its sampled value history.

**Promotion discipline.** A challenger shows as `eligible` only when the
race is at least **20 trading days** old *and* it is beating the champion
shadow *and* its max drawdown is no worse. Eligibility changes nothing
by itself — promotion is Jon's call, made from the nightly reports, and
applied by hand. Until the window matures, treat the daily standings as
what they mostly are on a ~$100 book: noise with a storyline.

### Playbook v5: the four-seat panel

Jon's standing rule: every trading decision for the real book is run
through four minds — **Helios, Hermes, Claude and Google** — each
forming its own conclusion independently, then a consensus, every time.
The panel convenes outside this service (a Helios cycle fetches the
context, collects the four blind ballots, and submits the consensus);
the service exposes the plumbing and enforces the rules in code:

- `GET /api/v1/paper/context` — the exact pre-decision context a
  session would use right now: the account, positions with their entry/
  stop/R stats, the qualified candidates, the earnings-vetoed names,
  the risk state — plus `pending_code_exits`, the code exits that
  *would* fire if a session ran now, computed without executing
  anything. Read-only.
- `POST /api/v1/paper/panel-act` — the seats' votes and the panel's
  decision (the same shape a Hermes reply takes). The session pipeline
  runs exactly as for Hermes — day roll, backfill, code exits first,
  breakers, qualification — with the panel decision in place of the
  Hermes call, and the votes plus the per-decision consensus outcomes
  stored in the session record.
- `POST /api/v1/paper/panel-mode` — `{"enabled": true|false}` persists
  the panel switch in the state file.

**The consensus, verified in code, not taken on trust.** A buy needs at
least **3 of the 4 seats** naming the same ticker; a discretionary sell
needs the same. When fewer than four seats voted, *every* seat present
must agree — a missing seat raises the bar, never lowers it. Any seat's
**veto** naming a ticker blocks its buy outright, however the rest
voted. Holds need nothing. And consensus is necessary, not sufficient:
qualification, code sizing, the position caps and the breakers still
apply after it, exactly as they do to Hermes.

**What never waits for the panel.** The code exits — stop-loss, VWAP
loss, profit target, time stop — and the breakers fire first inside a
panel session and on their own in the guardian and the 15:55 flatten,
panel or no panel. The shadow and challenger books never panel at all:
they are the control group the panel is scored against.

**Panel mode.** While the switch is on, the loop stops running
automatic real-book sessions at the half-hour slots and leaves them to
the panel cycle; the guardian, the flatten and the mechanical books
carry on unchanged. `panel-act` works in either mode — an explicit
external decision is always honored — which is how proof cycles run
before the switch is flipped.

The loop is its own systemd user service on Nexus, next to `trader.service`:

```ini
# ~/.config/systemd/user/trader-paper.service
[Unit]
Description=trader-1 paper account: Hermes decision sessions
After=network-online.target
[Service]
WorkingDirectory=%h/trader-1
ExecStart=%h/trader-1/.venv/bin/trader paper loop
Restart=always
[Install]
WantedBy=default.target
```

`systemctl --user enable --now trader-paper`.

The app's own checks: `cd android && ./gradlew :core:test :app:recordRoborazziDebug
:app:lintDebug`. `tests/test_app_contract.py` keeps the results file and the app's sample
copy in `android/fixtures/` the same shape; `python -m tests.test_app_contract` refreshes it.
The paper account below is the practice account the app's `PracticeAccount` interface in
`android/core` was drawn for.

### Playbook v6: the crypto challenger

One more book joins the lab — a crypto book, trading a market that
never closes, under Jon's two orders: *split the pot*, and *with
altcoins, sell the moment they start sliding*.

**The universe.** BTC-USD and ETH-USD (the majors) plus six altcoins —
SOL, XRP, DOGE, ADA, AVAX, LINK (all `-USD` pairs via yfinance, 30-minute
bars throughout; every ticker was verified returning bars before it was
admitted). The "day" is the Eastern calendar day: the day open is its
first 30-minute bar, VWAP runs over the day's bars, the noise band is
per 30-minute slot over the full 24 hours, and RVOL divides the volume
so far today by the average cumulative volume at the same slot over
prior days. Relative strength is measured against **BTC** the way the
equity books measure it against SPY: an altcoin must be *beating
Bitcoin* (rs > 0), not merely rising, and BTC qualifies on its own
gates. The entry gates are otherwise the champion's — above the band
and above VWAP, top-3 by relative strength, RVOL ≥ 1.0 — with no entry
window and no earnings veto: the market never closes and coins don't
report earnings.

**The split stake.** The crypto book is seeded once at **$75** — half
of the $150 the lab started with — and receives **half of each future
deposit** (a per-book mirror fraction of 0.5 in the race bookkeeping).
The equity books keep their established bases and full mirroring,
untouched. On the scorecard it stands as one more variant, judged
against its own base ($75 plus the halved deposits) under the same
20-trading-day eligibility rule as the other challengers.

**Per-tier costs.** Crypto fills pay what crypto actually costs, not
the equity 5bp: **50bp a side on the majors, 150bp a side on the
altcoins**. (The `TRADER_SLIPPAGE_BPS` override governs equities only.)

**The tight altcoin exits.** Majors run the champion exits unchanged
(entry-VWAP stop, VWAP loss, +2R target, 90-minute time stop). The
altcoins run Jon's tight rules, in this order:

- **Hard stop** — price at or below entry × 0.94: out, whatever the
  path was. (Buys are also *sized* against this stop, not the VWAP.)
- **Trailing slide stop** — price at or below 96% of the position's
  peak price since entry (−4% from the top): out. The peak is
  persisted in the position at every evaluation, so the ratchet
  survives restarts.
- **VWAP loss**, as the champion's.
- **+2R profit target**, as the champion's.
- **60-minute time stop** for a trade that hasn't reached +1R.

The logic is asymmetry: an altcoin that moons keeps riding until it
gives back 4% from its peak, while a loser is capped near −6% plus
costs. The system does not predict moonshots; it reacts to confirmed
momentum and refuses to ride a slide down.

**Schedule and breakers.** A mechanical crypto session runs every 30
minutes **around the clock**, and the guardian sweeps the crypto book
every five minutes whenever it holds a position — so the loop now
wakes at least every five minutes at 3 AM too, if a coin is open. The
book's breakers mirror the equity set on its own numbers (−2% Eastern
day blocks new buys, −3% flattens the book, −20% peak drawdown halts,
a stopped-out coin is banned for the day; max 2 positions, max 3 buys
per day, 1% risk sizing with the same 25%/50% caps). There is **no
15:55 flatten** — the equity books still flatten on schedule; the
crypto book holds through it, because its market has no close.

**The honest note.** These are paper fills. In a real altcoin slide,
liquidity vanishes and spreads blow out exactly when the trailing stop
fires — a live fill would likely be worse than even the 150bp modeled
here, sometimes much worse. The crypto book measures whether the
*momentum-plus-tight-exits* shape has anything to it; it does not
prove what live trading would have kept.

### Playbook v7: the lab view

No trading changes — v7 opens the lab up to the phone. The scorecard
always carried the lab books as one-line variants, but the app only
rendered the three main lines, so no book's positions or trades could
be seen anywhere. Now `GET /api/v1/paper/lab/{name}` serves one book
in full — `champion` (the shadow), `tight`, `loose`, `runner`, `fast`,
`crypto` — priced through the same quote paths as the scorecard:
cash and total value, the return against the book's *own* base (the
crypto book's $75 included), its positions with the stop each is
judged against, its newest 50 trades with the system's reason
strings, and its buys today. An unknown name is a 404. In the app,
the scorecard's new **Lab books** list shows every variant; tapping
one opens that book's page, refetched on open.

## Data

Free sources only, no accounts or keys:

- **Yahoo Finance** via `yfinance` (the default): split- and dividend-adjusted.
- **Stooq**: plain CSV download, adjusted, no extra package.
- **Your own CSVs**.

Every file is checked on load: dates unique and in order, no missing prices, prices above
zero, open and close inside the day's high-low. Several tickers are aligned on the days they
all traded.

One honest limit: these free sources only list tickers that exist today. A backtest that
picks *individual stocks* from today's list has survivorship bias (the delisted losers are
missing). Broad ETFs, which this stage uses, are not affected. Clean delisted-stock data
(Norgate, about $630 a year) is a stage 1+ decision.

## Writing a strategy

```python
import pandas as pd
from trader.data import PriceData
from trader.strategies.base import Strategy


class Momentum(Strategy):
    """Hold each ticker whose 12-month return is positive."""

    name = "momentum"

    def __init__(self, lookback: int = 252) -> None:
        super().__init__(lookback=lookback)
        self.lookback = lookback

    def target_weights(self, prices: PriceData) -> pd.DataFrame:
        # Row t may use data up to and including day t; it trades at t+1's open.
        up = prices.close.pct_change(self.lookback) > 0
        return up.astype(float) / len(prices.tickers)
```

Register it in `src/trader/strategies/__init__.py` (`REGISTRY`), add it to the causality test
in `tests/test_strategies.py` (it runs over every registered strategy automatically), and write
its hypothesis in `research/IDEAS.md` **before** you run it.

Weights are the fraction of equity per ticker. Long-only, adding up to at most 1, is the
default the engine accepts (`allow_short` and `max_gross` relax it). A row that doesn't
change from the day before doesn't trade, so positions drift like a real holding.

## How the numbers are computed

- Trades fill at the next day's open. Cost per trade = notional x (half-spread + slippage +
  commission) + fee per order, paid from cash. Shares can be fractional.
- Equity is marked at each close. Returns, Sharpe and volatility use 252 trading days a year.
- **PSR** (Probabilistic Sharpe Ratio): chance the true Sharpe is above 0, allowing for the
  number of days and for skewed, fat-tailed returns.
- **DSR** (Deflated Sharpe Ratio): the same, but against the best Sharpe you'd expect by luck
  after trying as many variants as the research log shows for this set of tickers.
- Walk-forward counts every combination in its grid as a variant tried.

## The stage 0 gate

From the plan: *the harness reproduces buy-and-hold exactly, and a test suite runs on every
push.*

- `tests/test_engine.py` checks engine buy-and-hold against a closed-form calculation, with
  and without costs, on one and several tickers, from several start dates.
- `trader selfcheck` runs the same check on real downloaded data.
- GitHub Actions runs lint, formatting, type checks and the tests (with a 90% coverage floor)
  on every push and pull request, on Python 3.11 to 3.13 plus the oldest supported pandas.
- A second workflow downloads real prices every weekday evening, runs `selfcheck`, the example
  strategy and a walk-forward, posts the scorecards on the run's summary page, and publishes
  the results file the phone app reads.

## Next: stage 1

A slow, published rule (trend following or momentum on a handful of broad ETFs) tested
walk-forward. To move on it has to beat buy-and-hold on drawdown or risk-adjusted return,
out-of-sample, **at double costs**, with settings that stay stable from window to window.

## Development

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy src && pytest --cov
```
