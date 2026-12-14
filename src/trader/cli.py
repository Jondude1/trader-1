"""Command line: ``trader <command> --help`` for each command's options."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from trader import __version__
from trader.costs import CostModel
from trader.data import DEFAULT_CACHE, SOURCES, DataError, PriceData, load_prices, load_ticker
from trader.engine import BacktestError, BacktestResult, buy_and_hold_reference, run_backtest
from trader.metrics import deflated_sharpe_ratio, summarize
from trader.report import scorecard, verdict
from trader.research_log import LOG_FILE, ResearchLog
from trader.strategies import REGISTRY, BuyAndHold, LookAheadError, assert_causal, make_strategy
from trader.validation import (
    DASHBOARD_FILE,
    SPLIT_NAMES,
    SPLITS_FILE,
    Splits,
    load_splits,
    save_splits,
    walk_forward,
)


class CliError(Exception):
    """A user-facing error: printed without a traceback, exit code 2."""


def _coerce(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def parse_params(items: Sequence[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items or []:
        if "=" not in item:
            raise CliError(f"--param needs name=value, got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = _coerce(v.strip())
    return out


def parse_grid(items: Sequence[str] | None) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for item in items or []:
        if "=" not in item:
            raise CliError(f"--grid needs name=v1,v2,..., got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = [_coerce(x.strip()) for x in v.split(",") if x.strip()]
    return out


def _add_data_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--tickers", nargs="+", required=True, help="e.g. SPY or SPY TLT GLD")
    p.add_argument(
        "--source",
        choices=SOURCES,
        default="yahoo",
        help="csv = files in --data-dir; yahoo/stooq download and cache (default yahoo)",
    )
    p.add_argument("--data-dir", default="data", help="folder with <TICKER>.csv for --source csv")
    p.add_argument("--cache-dir", default=str(DEFAULT_CACHE))
    p.add_argument("--refresh", action="store_true", help="download again even if cached")


def _add_run_args(p: argparse.ArgumentParser) -> None:
    _add_data_args(p)
    p.add_argument("--strategy", default="sma_trend", choices=sorted(REGISTRY))
    p.add_argument(
        "--split",
        choices=SPLIT_NAMES,
        default="research",
        help="research = train + validation (default); test is locked, needs --final",
    )
    p.add_argument("--start", help="narrow the period (YYYY-MM-DD)")
    p.add_argument("--end", help="narrow the period (YYYY-MM-DD)")
    p.add_argument(
        "--final",
        action="store_true",
        help="allow touching the locked test period (do this once, at the end)",
    )
    p.add_argument("--capital", type=float, default=100_000.0)
    p.add_argument("--cash-rate", type=float, default=0.0, help="yearly interest on idle cash")
    p.add_argument("--half-spread-bps", type=float, default=1.0)
    p.add_argument("--slippage-bps", type=float, default=2.0)
    p.add_argument("--commission-bps", type=float, default=0.0)
    p.add_argument("--fee-per-order", type=float, default=0.0)
    p.add_argument("--note", default="", help="your hypothesis or what changed; saved in the log")
    p.add_argument("--no-log", action="store_true", help="don't record this run")
    p.add_argument("--log", default=str(LOG_FILE))
    p.add_argument("--splits", default=str(SPLITS_FILE))
    p.add_argument("--out", help="folder to save equity curves, trades and the summary")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trader", description="Honest backtests, scored against buy-and-hold."
    )
    parser.add_argument("--version", action="version", version=f"trader {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch", help="download and cache daily prices")
    p.add_argument("tickers", nargs="+")
    p.add_argument("--source", choices=[s for s in SOURCES if s != "csv"], default="yahoo")
    p.add_argument("--cache-dir", default=str(DEFAULT_CACHE))

    p = sub.add_parser("backtest", help="run a strategy and compare it with buy-and-hold")
    _add_run_args(p)
    p.add_argument(
        "--param",
        action="append",
        metavar="NAME=VALUE",
        help="strategy setting, repeatable, e.g. --param lookback=200",
    )

    p = sub.add_parser("walkforward", help="choose settings on past windows, score on unseen ones")
    _add_run_args(p)
    p.add_argument(
        "--grid",
        action="append",
        metavar="NAME=V1,V2",
        help="settings to choose from, e.g. --grid lookback=100,150,200",
    )
    p.add_argument("--train-years", type=float, default=5.0)
    p.add_argument("--test-years", type=float, default=1.0)
    p.add_argument("--metric", default="sharpe", help="score used to pick settings")

    p = sub.add_parser("selfcheck", help="prove the harness on real data (the stage 0 gate)")
    _add_data_args(p)

    p = sub.add_parser("log", help="show every variant tried and test-period use")
    p.add_argument("--log", default=str(LOG_FILE))

    sub.add_parser("strategies", help="list built-in strategies")

    p = sub.add_parser("export", help="write the daily results file the phone app reads")
    p.add_argument("--dashboard", default=str(DASHBOARD_FILE), help="runs to include")
    p.add_argument("--source", choices=SOURCES, default="yahoo")
    p.add_argument("--data-dir", default="data")
    p.add_argument("--cache-dir", default=str(DEFAULT_CACHE))
    p.add_argument("--log", default=str(LOG_FILE))
    p.add_argument("--splits", default=str(SPLITS_FILE))
    p.add_argument("--out", default="results/latest.json")

    p = sub.add_parser("serve", help="run the JSON API the phone app uses for new backtests")
    p.add_argument("--host", default="127.0.0.1", help="use your Tailscale address, not 0.0.0.0")
    p.add_argument("--port", type=int, default=8770)
    p.add_argument("--source", choices=SOURCES, default="yahoo")
    p.add_argument("--data-dir", default="data")
    p.add_argument("--cache-dir", default=str(DEFAULT_CACHE))
    p.add_argument("--log", default=str(LOG_FILE))
    p.add_argument("--splits", default=str(SPLITS_FILE))
    p.add_argument(
        "--token",
        default=os.environ.get("TRADER_API_TOKEN"),
        help="shared secret the app must send (default: $TRADER_API_TOKEN, none if unset)",
    )

    p = sub.add_parser("paper", help="the paper account Hermes manages with fake money")
    p.add_argument(
        "--state",
        default=os.environ.get("TRADER_PAPER_STATE", "paper/state.json"),
        help="paper account state file (default: $TRADER_PAPER_STATE or paper/state.json)",
    )
    paper_sub = p.add_subparsers(dest="paper_command", required=True)
    paper_sub.add_parser("status", help="print the account snapshot at live prices")
    paper_sub.add_parser(
        "scorecard",
        help="print the Playbook v3 race: real vs signals-only shadow vs SPY buy-and-hold",
    )
    paper_sub.add_parser("session", help="run one Playbook v2 session now")
    paper_sub.add_parser(
        "flatten",
        help="sell every paper position now (the 15:55 close-out, run by hand)",
    )
    paper_sub.add_parser(
        "loop",
        help="run sessions every 30 min while the market is open (9:30-16:00 ET), Mon-Fri",
    )
    return parser


def _costs(args: argparse.Namespace) -> CostModel:
    return CostModel(
        args.half_spread_bps, args.slippage_bps, args.commission_bps, args.fee_per_order
    )


def _prices(args: argparse.Namespace) -> PriceData:
    return load_prices(
        args.tickers,
        source=args.source,
        data_dir=args.data_dir,
        cache_dir=args.cache_dir,
        refresh=args.refresh,
    )


def _period(
    args: argparse.Namespace, prices: PriceData, log: ResearchLog
) -> tuple[str, Any, Any, Splits | None]:
    """Resolve the split into dates, enforcing the locked test period."""
    splits_path = Path(args.splits)
    splits = load_splits(splits_path)
    if splits is None:
        splits = Splits.from_fractions(prices.dates)
        save_splits(splits, splits_path)
        print(
            f"Locked the split dates in {splits_path}: validation from "
            f"{splits.validation_start}, test from {splits.test_start}. Commit this file."
        )
    start, end = splits.bounds(args.split)
    if args.start:
        start = max(pd.Timestamp(args.start), start) if start is not None else args.start
    if args.end:
        end = min(pd.Timestamp(args.end), end) if end is not None else args.end
    touches_test = end is None or pd.Timestamp(end) >= pd.Timestamp(splits.test_start)
    if touches_test and not args.final:
        raise CliError(
            f"this period reaches the locked test period (from {splits.test_start}). "
            "Use --split research for development; add --final only for the one final check."
        )
    if touches_test:
        uses = log.test_uses()
        if uses:
            print(
                f"WARNING: the test period has already been looked at {uses} time(s). "
                "These results are no longer truly out-of-sample.\n"
            )
    label = "test" if touches_test else args.split
    return label, start, end, splits


def _summary(res: BacktestResult) -> dict[str, Any]:
    return summarize(
        res.equity, res.initial_capital, res.trades, res.weights, float(res.daily_costs.sum())
    )


def _report_and_log(
    args: argparse.Namespace,
    prices: PriceData,
    kind: str,
    label: str,
    strategy_name: str,
    params: dict[str, Any],
    res: BacktestResult,
    res2: BacktestResult,
    variants: list[dict[str, Any]] | None,
    extra: dict[str, Any],
    log: ResearchLog,
) -> dict[str, Any]:
    costs = res.costs
    bench = run_backtest(
        prices,
        BuyAndHold(),
        costs=costs,
        start=res.start,
        end=res.end,
        initial_capital=args.capital,
        cash_rate=args.cash_rate,
    )
    s1, s2, b1 = _summary(res), _summary(res2), _summary(bench)
    if not args.no_log:
        log.append(
            kind=kind,
            split=label,
            strategy=strategy_name,
            params=params,
            variants=variants,
            tickers=prices.tickers,
            source=args.source,
            start=s1["start"],
            end=s1["end"],
            costs=costs.to_dict(),
            note=args.note,
            metrics=s1,
            metrics_2x=s2,
            benchmark=b1,
            **extra,
        )
    trials = max(log.trial_count(prices.tickers), len(variants or [params]))
    s1["trials"] = trials
    s1["dsr"] = deflated_sharpe_ratio(res.returns, trials, log.trial_sharpes(prices.tickers))
    title = f"{strategy_name}" if kind == "backtest" else "walk-forward"
    print(f"{title} on {', '.join(prices.tickers)}  [{label} period]\n")
    print(scorecard([(title, s1), (f"{title} @2x costs", s2), ("buy-and-hold", b1)]))
    print()
    for line in verdict(s1, s2, b1):
        print(line)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        curves = pd.DataFrame(
            {"strategy": res.equity, "strategy_2x": res2.equity, "buy_and_hold": bench.equity}
        )
        curves.to_csv(out / "equity.csv", index_label="date")
        res.trades.to_csv(out / "trades.csv", index=False)
        (out / "summary.json").write_text(
            json.dumps(
                {"strategy": s1, "strategy_2x": s2, "buy_and_hold": b1}, indent=2, default=str
            )
        )
        print(f"\nSaved equity.csv, trades.csv and summary.json to {out}")
    return s1


def cmd_backtest(args: argparse.Namespace) -> int:
    prices = _prices(args)
    log = ResearchLog(Path(args.log))
    label, start, end, _ = _period(args, prices, log)
    params = parse_params(args.param)
    strategy = make_strategy(args.strategy, **params)
    costs = _costs(args)
    kw = {"start": start, "end": end, "initial_capital": args.capital, "cash_rate": args.cash_rate}
    res = run_backtest(prices, strategy, costs=costs, **kw)
    res2 = run_backtest(prices, strategy, costs=costs.scaled(2.0), **kw)
    _report_and_log(
        args, prices, "backtest", label, args.strategy, strategy.params, res, res2, None, {}, log
    )
    return 0


def cmd_walkforward(args: argparse.Namespace) -> int:
    prices = _prices(args)
    log = ResearchLog(Path(args.log))
    label, start, end, _ = _period(args, prices, log)
    grid = parse_grid(args.grid)
    factory = REGISTRY[args.strategy]
    costs = _costs(args)
    train_days, test_days = int(args.train_years * 252), int(args.test_years * 252)
    kw = {
        "grid": grid,
        "train_days": train_days,
        "test_days": test_days,
        "metric": args.metric,
        "start": start,
        "end": end,
        "initial_capital": args.capital,
    }
    wf = walk_forward(prices, factory, costs=costs, **kw)
    wf2 = walk_forward(prices, factory, costs=costs.scaled(2.0), **kw)
    from trader.validation import expand_grid

    variants = expand_grid(grid)
    print("Settings chosen in each window (picked on training data only):")
    print(wf.windows.to_string(index=False))
    print()
    _report_and_log(
        args,
        prices,
        "walkforward",
        label,
        args.strategy,
        {"grid": grid},
        wf.result,
        wf2.result,
        variants,
        {"windows": wf.windows.astype(str).to_dict(orient="records")},
        log,
    )
    return 0


def cmd_selfcheck(args: argparse.Namespace) -> int:
    prices = _prices(args)
    costs = CostModel()
    res = run_backtest(prices, BuyAndHold(), costs=costs)
    ref = buy_and_hold_reference(prices, costs=costs)
    rel = float(((res.equity - ref).abs() / ref).max())
    ok = rel < 1e-9 and len(res.trades) == len(prices.tickers)
    print(
        f"Buy-and-hold through the engine vs closed form on {len(res.equity)} days: "
        f"largest difference {rel:.2e} ({'OK' if ok else 'FAIL'})"
    )
    failures = 0 if ok else 1
    for name, cls in sorted(REGISTRY.items()):
        try:
            assert_causal(cls(), prices)
            print(f"{name}: no look-ahead found")
        except LookAheadError as exc:
            print(f"{name}: LOOK-AHEAD: {exc}")
            failures += 1
    return 0 if failures == 0 else 1


def cmd_fetch(args: argparse.Namespace) -> int:
    for t in args.tickers:
        bars = load_ticker(t, source=args.source, cache_dir=args.cache_dir, refresh=True)
        print(f"{t.upper()}: {len(bars)} days, {bars.index[0].date()} to {bars.index[-1].date()}")
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    log = ResearchLog(Path(args.log))
    entries = log.entries()
    trials = log.trials()
    print(
        f"{len(entries)} run(s) logged, {len(trials)} distinct variant(s) tried, "
        f"locked test period looked at {log.test_uses()} time(s)."
    )
    for e in entries:
        m = e.get("metrics") or {}
        sharpe = m.get("sharpe")
        sharpe_txt = f"{sharpe:.2f}" if isinstance(sharpe, int | float) else "-"
        print(
            f"{e.get('time', '')[:10]}  {e.get('kind', ''):11}  {e.get('split', ''):10}  "
            f"{e.get('strategy', '')} {json.dumps(e.get('params'))}  sharpe {sharpe_txt}  "
            f"{e.get('note', '')}"
        )
    return 0


def _locked_splits(path: str) -> Splits:
    splits = load_splits(Path(path))
    if splits is None:
        raise CliError(
            f"no split dates in {path}; run one backtest first so the test period gets locked"
        )
    return splits


def cmd_export(args: argparse.Namespace) -> int:
    from trader.server import cached_loader
    from trader.service import build_bundle

    try:
        specs = json.loads(Path(args.dashboard).read_text())["runs"]
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise CliError(f"could not read the runs to export from {args.dashboard}: {exc}") from None
    load = cached_loader(args.source, cache_dir=args.cache_dir, data_dir=args.data_dir)
    bundle = build_bundle(
        specs, load, _locked_splits(args.splits), ResearchLog(Path(args.log)), args.source
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bundle, separators=(",", ":"), allow_nan=False) + "\n")
    gate = "passed" if bundle["selfcheck"] and bundle["selfcheck"]["ok"] else "FAILED"
    print(f"Wrote {len(bundle['runs'])} run(s) to {out}; gate check {gate}.")
    return 0 if gate == "passed" else 1


def cmd_serve(args: argparse.Namespace) -> int:  # pragma: no cover - blocks until stopped
    from trader.server import TraderAPI, cached_loader, serve

    api = TraderAPI(
        cached_loader(args.source, cache_dir=args.cache_dir, data_dir=args.data_dir),
        _locked_splits(args.splits),
        ResearchLog(Path(args.log)),
        args.source,
        token=args.token,
    )
    if args.host in ("0.0.0.0", "::") and not args.token:
        print("WARNING: listening on every network with no token. Prefer your Tailscale address.")
    serve(api, args.host, args.port)
    return 0


def cmd_strategies(_: argparse.Namespace) -> int:
    for name, cls in sorted(REGISTRY.items()):
        doc = (cls.__doc__ or "").strip().splitlines()[0] if cls.__doc__ else ""
        print(f"{name:14} {doc}")
    return 0


def cmd_paper(args: argparse.Namespace) -> int:
    from trader.paper import PaperAccount, get_quotes, now_et

    account = PaperAccount(args.state)
    if args.paper_command == "status":
        from trader.session import next_session_after

        nxt = next_session_after(now_et()).isoformat(timespec="seconds")
        snapshot = account.snapshot(get_quotes(_paper_tickers(account)), next_session_at=nxt)
        print(json.dumps(snapshot, indent=2))
        return 0
    if args.paper_command == "scorecard":
        books = [account, *(book for _name, book in account.lab_books())]
        tickers = list(
            dict.fromkeys(
                [*_paper_tickers(account), *(t for book in books for t in book.held_tickers())]
            )
        )
        tickers = list(dict.fromkeys([*tickers, *account.crypto_book().held_tickers()]))
        quotes = get_quotes(tickers)
        before = account.snapshot(quotes)
        account.ensure_race(float(before["total_value"]), quotes.get("SPY"), now_et())
        account.ensure_variants(float(before["total_value"]), now_et())
        account.ensure_crypto(now_et())
        print(json.dumps(account.scorecard(quotes), indent=2))
        return 0
    if args.paper_command == "session":
        from trader.hermes import HermesClient
        from trader.session import run_session

        session = run_session(account, HermesClient())
        snapshot = account.snapshot(get_quotes(_paper_tickers(account)))
        print(json.dumps({"session": session, "snapshot": snapshot}, indent=2))
        return 0
    if args.paper_command == "flatten":
        from trader.session import flatten_positions

        books = [account, *(book for _name, book in account.lab_books())]
        held = [t for book in books for t in book.held_tickers()]
        quotes = get_quotes(held)
        exits = []
        for book in books:
            exits += flatten_positions(book, quotes, mark_day_done=True)
        snapshot = account.snapshot(get_quotes(_paper_tickers(account)))
        print(
            json.dumps(
                {"flattened": [e["trade"] for e in exits], "snapshot": snapshot},
                indent=2,
            )
        )
        return 0
    if args.paper_command == "loop":  # pragma: no cover - blocks until stopped
        from trader.hermes import HermesClient
        from trader.session import run_loop

        run_loop(account, HermesClient())
        return 0
    raise CliError(f"unknown paper command {args.paper_command!r}")  # pragma: no cover


def _paper_tickers(account: Any) -> list[str]:
    from trader.paper import WATCHLIST

    return list(dict.fromkeys([*WATCHLIST, *account.held_tickers()]))


COMMANDS = {
    "fetch": cmd_fetch,
    "backtest": cmd_backtest,
    "walkforward": cmd_walkforward,
    "selfcheck": cmd_selfcheck,
    "log": cmd_log,
    "strategies": cmd_strategies,
    "export": cmd_export,
    "serve": cmd_serve,
    "paper": cmd_paper,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except (CliError, DataError, BacktestError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
