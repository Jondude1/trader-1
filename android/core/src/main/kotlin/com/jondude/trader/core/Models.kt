package com.jondude.trader.core

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** The newest results-file shape this app understands (Python's `SCHEMA_VERSION`). */
const val SUPPORTED_SCHEMA = 1

/** Lenient JSON: new fields from a newer backtester are ignored, not fatal. */
val TraderJson: Json = Json {
    ignoreUnknownKeys = true
    explicitNulls = false
    coerceInputValues = true
    encodeDefaults = true
}

/** The daily results file published by the Real-data backtest workflow. */
@Serializable
data class ResultsBundle(
    val schema: Int,
    @SerialName("generated_at") val generatedAt: String,
    @SerialName("trader_version") val traderVersion: String = "",
    val commit: String? = null,
    val source: String = "",
    val data: DataRange? = null,
    val splits: SplitDates,
    val selfcheck: SelfCheck? = null,
    val runs: List<Run> = emptyList(),
    val log: LogSummary = LogSummary(),
)

@Serializable
data class DataRange(
    val first: String,
    val last: String,
    val tickers: List<String> = emptyList(),
)

@Serializable
data class SplitDates(
    @SerialName("validation_start") val validationStart: String,
    @SerialName("test_start") val testStart: String,
)

@Serializable
data class SelfCheck(
    val ok: Boolean,
    val tickers: List<String> = emptyList(),
    val days: Int = 0,
    @SerialName("max_difference") val maxDifference: Double? = null,
    val strategies: List<StrategyCheck> = emptyList(),
)

@Serializable
data class StrategyCheck(val name: String, val causal: Boolean, val message: String = "")

/** One backtest or walk-forward, scored against buy-and-hold at 1x and 2x costs. */
@Serializable
data class Run(
    val id: String,
    val kind: String,
    val title: String,
    val tickers: List<String>,
    val strategy: String,
    val params: JsonObject = JsonObject(emptyMap()),
    val split: String = "research",
    val source: String = "",
    val costs: Map<String, Double> = emptyMap(),
    val capital: Double = 100_000.0,
    val note: String = "",
    @SerialName("ran_at") val ranAt: String = "",
    val logged: Boolean = false,
    val columns: Columns,
    val verdict: List<String> = emptyList(),
    val curve: Curve,
    val windows: List<Window> = emptyList(),
) {
    val isWalkForward: Boolean get() = kind == "walkforward"
}

@Serializable
data class Columns(
    val strategy: Metrics,
    @SerialName("strategy_2x") val strategy2x: Metrics,
    @SerialName("buy_and_hold") val buyAndHold: Metrics,
)

/** The scorecard for one column. Any number can be missing (NaN on the Python side). */
@Serializable
data class Metrics(
    val start: String = "",
    val end: String = "",
    val years: Double? = null,
    @SerialName("final_equity") val finalEquity: Double? = null,
    @SerialName("total_return") val totalReturn: Double? = null,
    val cagr: Double? = null,
    val volatility: Double? = null,
    val sharpe: Double? = null,
    val sortino: Double? = null,
    @SerialName("max_drawdown") val maxDrawdown: Double? = null,
    @SerialName("max_drawdown_days") val maxDrawdownDays: Double? = null,
    val calmar: Double? = null,
    val psr: Double? = null,
    val exposure: Double? = null,
    val orders: Double? = null,
    @SerialName("turnover_per_year") val turnoverPerYear: Double? = null,
    @SerialName("costs_paid") val costsPaid: Double? = null,
    val trials: Double? = null,
    val dsr: Double? = null,
)

/** Equity curves, already thinned to a phone-sized number of points. */
@Serializable
data class Curve(
    val dates: List<String>,
    val strategy: List<Double>,
    @SerialName("strategy_2x") val strategy2x: List<Double>,
    @SerialName("buy_and_hold") val buyAndHold: List<Double>,
) {
    val size: Int get() = dates.size
}

/** One walk-forward window: settings chosen on training data, then traded unseen. */
@Serializable
data class Window(
    @SerialName("train_start") val trainStart: String,
    @SerialName("train_end") val trainEnd: String,
    @SerialName("test_start") val testStart: String,
    @SerialName("test_end") val testEnd: String,
    val chosen: JsonObject = JsonObject(emptyMap()),
    @SerialName("train_score") val trainScore: Double? = null,
)

@Serializable
data class LogSummary(
    val runs: Int = 0,
    val variants: Int = 0,
    @SerialName("test_uses") val testUses: Int = 0,
    val recent: List<LogEntry> = emptyList(),
)

@Serializable
data class LogEntry(
    val id: String? = null,
    val time: String? = null,
    val kind: String? = null,
    val split: String? = null,
    val strategy: String? = null,
    val params: JsonElement? = null,
    val tickers: List<String> = emptyList(),
    val start: String? = null,
    val end: String? = null,
    val sharpe: Double? = null,
    val cagr: Double? = null,
    @SerialName("max_drawdown") val maxDrawdown: Double? = null,
    @SerialName("benchmark_sharpe") val benchmarkSharpe: Double? = null,
    val note: String = "",
    val via: String = "terminal",
)

/** `GET /api/v1/health` from `trader serve`. */
@Serializable
data class Health(
    val ok: Boolean,
    val service: String = "",
    val version: String = "",
    val schema: Int = 0,
    val source: String = "",
    val splits: SplitDates? = null,
    val periods: List<String> = emptyList(),
)

@Serializable
data class StrategyList(val strategies: List<StrategyInfo>)

@Serializable
data class StrategyInfo(
    val name: String,
    val summary: String = "",
    val params: List<ParamInfo> = emptyList(),
)

@Serializable
data class ParamInfo(val name: String, val default: JsonPrimitive)

/** `POST /api/v1/runs`. Mirrors Python's `RunRequest`; the server validates it again. */
@Serializable
data class RunRequest(
    val kind: String,
    val tickers: List<String>,
    val strategy: String,
    val params: Map<String, JsonPrimitive> = emptyMap(),
    val grid: Map<String, List<JsonPrimitive>> = emptyMap(),
    val split: String = "research",
    val start: String? = null,
    val end: String? = null,
    val capital: Double = 100_000.0,
    @SerialName("half_spread_bps") val halfSpreadBps: Double = 1.0,
    @SerialName("slippage_bps") val slippageBps: Double = 2.0,
    @SerialName("commission_bps") val commissionBps: Double = 0.0,
    @SerialName("fee_per_order") val feePerOrder: Double = 0.0,
    @SerialName("train_years") val trainYears: Double = 5.0,
    @SerialName("test_years") val testYears: Double = 1.0,
    val metric: String = "sharpe",
    val note: String = "",
    val title: String = "",
)

/**
 * The paper-trading account (`GET /api/v1/paper`): fake money only. Hermes
 * trades it on its own schedule; the app adds money in fixed $50/$100 taps
 * and can ask for a session right now. Percentages are fractions, like
 * everywhere else in this file.
 */
@Serializable
data class PaperSnapshot(
    val cash: Double = 0.0,
    @SerialName("deposits_total") val depositsTotal: Double = 0.0,
    val positions: List<PaperPosition> = emptyList(),
    @SerialName("positions_value") val positionsValue: Double = 0.0,
    @SerialName("total_value") val totalValue: Double = 0.0,
    @SerialName("total_pnl") val totalPnl: Double = 0.0,
    @SerialName("updated_at") val updatedAt: String = "",
    @SerialName("next_session_at") val nextSessionAt: String? = null,
    @SerialName("last_session") val lastSession: PaperLastSession? = null,
    val watchlist: List<String> = emptyList(),
)

/** The most recent Hermes session, as the snapshot summarizes it. */
@Serializable
data class PaperLastSession(
    val at: String = "",
    val note: String = "",
    @SerialName("trades_made") val tradesMade: Int = 0,
)

@Serializable
data class PaperPosition(
    val ticker: String,
    val shares: Double = 0.0,
    @SerialName("avg_cost") val avgCost: Double = 0.0,
    val price: Double = 0.0,
    val value: Double = 0.0,
    val pnl: Double = 0.0,
    @SerialName("pnl_pct") val pnlPct: Double = 0.0,
)

/** One filled paper trade (`GET /api/v1/paper/trades`, newest first). */
@Serializable
data class PaperTrade(
    val id: String = "",
    val at: String = "",
    val action: String = "",
    val ticker: String = "",
    val shares: Double = 0.0,
    val price: Double = 0.0,
    val amount: Double = 0.0,
    val reason: String = "",
)

@Serializable
data class PaperTrades(val trades: List<PaperTrade> = emptyList())

/** `POST /api/v1/paper/deposit`. Only 50 and 100 are valid; the server checks again. */
@Serializable
data class PaperDepositRequest(val amount: Int)

/** `POST /api/v1/paper/act`: the session Hermes just ran, and the account after it. */
@Serializable
data class PaperActResponse(
    val session: PaperSession,
    val snapshot: PaperSnapshot,
)

/**
 * One Hermes trading session. [decisions] is whatever Hermes reported
 * considering, kept as raw JSON — the screen shows the note and the trades
 * that actually happened, not the deliberation.
 */
@Serializable
data class PaperSession(
    val at: String = "",
    val note: String = "",
    val decisions: List<JsonElement> = emptyList(),
    val executed: List<PaperTrade> = emptyList(),
)

/** One line of the scorecard: a value now, and its return since the race start (a fraction). */
@Serializable
data class PaperScorecardLine(
    val value: Double = 0.0,
    @SerialName("return_pct") val returnPct: Double = 0.0,
)

/**
 * One lab book's line in the scorecard's `variants` array (Playbook v4+):
 * the signals-only shadow as "champion", the four challengers, and the
 * crypto book. [returnPct] is measured against the book's own base — the
 * crypto book's is its $75 stake, not the race's — so the app shows it as
 * the server computed it and never re-derives it.
 */
@Serializable
data class PaperScorecardVariant(
    val name: String = "",
    val value: Double = 0.0,
    @SerialName("return_pct") val returnPct: Double = 0.0,
    val trades: Int = 0,
    @SerialName("win_rate") val winRate: Double? = null,
    @SerialName("max_drawdown_pct") val maxDrawdownPct: Double = 0.0,
    @SerialName("started_date") val startedDate: String? = null,
    val eligible: Boolean = false,
)

/** How a lab book's scorecard name reads on screen: "tight" → "Tight". */
fun labBookTitle(name: String): String =
    name.replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }

/**
 * `GET /api/v1/paper/lab/{name}` (Playbook v7): one lab book opened up —
 * its cash and value, its positions with the stop each is judged against,
 * and its own trade log, so the Bitcoin in the crypto book is as visible
 * as anything Hermes holds.
 */
@Serializable
data class PaperLabBook(
    val name: String = "",
    val cash: Double = 0.0,
    val value: Double = 0.0,
    /** What the book started with (plus mirrored deposits): its return's denominator. */
    val base: Double = 0.0,
    @SerialName("return_pct") val returnPct: Double = 0.0,
    val positions: List<PaperLabPosition> = emptyList(),
    val trades: List<PaperTrade> = emptyList(),
    val day: PaperLabDay = PaperLabDay(),
)

/** One position in a lab book; [stopPrice] is null for a position that predates stops. */
@Serializable
data class PaperLabPosition(
    val ticker: String,
    val shares: Double = 0.0,
    @SerialName("avg_cost") val avgCost: Double = 0.0,
    val price: Double = 0.0,
    @SerialName("pnl_pct") val pnlPct: Double = 0.0,
    @SerialName("stop_price") val stopPrice: Double? = null,
) {
    /** What the position is worth now, from the fields the endpoint sends. */
    val value: Double get() = shares * price

    /** The position's gain or loss in dollars, from the same fields. */
    val pnl: Double get() = shares * (price - avgCost)
}

/** A lab book's per-day counters, as the book's risk bookkeeping tracks them. */
@Serializable
data class PaperLabDay(
    @SerialName("buys_today") val buysToday: Int = 0,
)

/**
 * `GET /api/v1/paper/scorecard`: the Playbook v3 race — Hermes's account
 * against the signals-only shadow and SPY buy-and-hold, all started from
 * the same value on the same day, scored over 60 trading days.
 */
@Serializable
data class PaperScorecard(
    @SerialName("race_start_date") val raceStartDate: String? = null,
    @SerialName("trading_days") val tradingDays: Int = 0,
    @SerialName("window_days") val windowDays: Int = 60,
    val real: PaperScorecardLine = PaperScorecardLine(),
    val shadow: PaperScorecardLine = PaperScorecardLine(),
    @SerialName("spy_hold") val spyHold: PaperScorecardLine = PaperScorecardLine(),
    /** The lab books racing under the three lines (Playbook v4+); empty before the race. */
    val variants: List<PaperScorecardVariant> = emptyList(),
)

@Serializable
internal data class ApiError(val error: String)
