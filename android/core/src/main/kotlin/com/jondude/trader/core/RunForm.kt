package com.jondude.trader.core

import kotlinx.serialization.json.JsonPrimitive

/** The "New run" form as plain data, turned into a [RunRequest] with friendly errors. */
data class RunForm(
    val kind: String = "backtest",
    val tickers: String = "SPY",
    val strategy: String = "sma_trend",
    /** Setting name → text typed. For a walk-forward, a comma list of values to choose from. */
    val settings: Map<String, String> = mapOf("lookback" to "200"),
    val split: String = "research",
    val capital: String = "100000",
    val halfSpreadBps: String = "1",
    val slippageBps: String = "2",
    val commissionBps: String = "0",
    val feePerOrder: String = "0",
    val trainYears: String = "5",
    val testYears: String = "1",
    val note: String = "",
) {
    /** The request, or a list of problems to show next to the form. */
    fun toRequest(): Result {
        val problems = mutableListOf<String>()
        val symbols = Tickers.parse(tickers)
        symbols.invalid.forEach { problems += "\"$it\" isn't a ticker symbol." }
        if (symbols.valid.isEmpty() && symbols.invalid.isEmpty()) problems += "Add at least one ticker."
        if (symbols.valid.size > Tickers.MAX) problems += "Use at most ${Tickers.MAX} tickers."

        fun number(label: String, text: String, lo: Double, hi: Double): Double {
            val v = text.trim().replace(",", "").toDoubleOrNull()
            if (v == null || v.isNaN() || v < lo || v > hi) {
                problems += "$label must be a number from ${plain(lo)} to ${plain(hi)}."
                return lo
            }
            return v
        }

        val params = mutableMapOf<String, JsonPrimitive>()
        val grid = mutableMapOf<String, List<JsonPrimitive>>()
        for ((name, raw) in settings) {
            val text = raw.trim()
            if (text.isEmpty()) continue // leave out: the strategy's default applies
            if (kind == "walkforward") {
                val values = text.split(',', ' ').map { it.trim() }.filter { it.isNotEmpty() }
                val parsed = values.map { value(it) }
                if (parsed.any { it == null }) {
                    problems += "$name values must be numbers separated by commas."
                } else {
                    grid[name] = parsed.filterNotNull().distinct()
                }
            } else {
                val v = value(text)
                if (v == null) problems += "$name must be a number." else params[name] = v
            }
        }
        if (kind == "walkforward") {
            if (grid.isEmpty()) problems += "Give at least one setting with values to choose from."
            val combos = grid.values.fold(1) { acc, list -> acc * list.size }
            if (combos > MAX_VARIANTS) problems += "That's $combos combinations; keep it to $MAX_VARIANTS or fewer."
        }

        val request = RunRequest(
            kind = kind,
            tickers = symbols.valid,
            strategy = strategy,
            params = if (kind == "backtest") params else emptyMap(),
            grid = if (kind == "walkforward") grid else emptyMap(),
            split = split,
            capital = number("Starting amount", capital, 100.0, 1e9),
            halfSpreadBps = number("Half spread", halfSpreadBps, 0.0, 500.0),
            slippageBps = number("Slippage", slippageBps, 0.0, 500.0),
            commissionBps = number("Commission", commissionBps, 0.0, 500.0),
            feePerOrder = number("Fee per order", feePerOrder, 0.0, 1000.0),
            trainYears = if (kind == "walkforward") number("Training years", trainYears, 1.0, 20.0) else 5.0,
            testYears = if (kind == "walkforward") number("Test years", testYears, 0.25, 5.0) else 1.0,
            note = note.trim().take(500),
        )
        if (split !in PERIODS) problems += "Pick the research, training or validation period."
        return if (problems.isEmpty()) Result.Ok(request) else Result.Invalid(problems)
    }

    sealed interface Result {
        data class Ok(val request: RunRequest) : Result
        data class Invalid(val problems: List<String>) : Result
    }

    companion object {
        const val MAX_VARIANTS = 50

        /** Periods the app may run. The test period is locked and never offered. */
        val PERIODS = listOf("research", "train", "validation")

        private fun value(text: String): JsonPrimitive? {
            text.toLongOrNull()?.let { return JsonPrimitive(it) }
            text.toDoubleOrNull()?.takeIf { it.isFinite() }?.let { return JsonPrimitive(it) }
            return null
        }

        private fun plain(v: Double): String =
            if (v == Math.floor(v) && v < 1e15) String.format(java.util.Locale.US, "%,d", v.toLong()) else v.toString()
    }
}

/** Ticker symbols typed by a person: "spy, tlt gld" → SPY, TLT, GLD. */
object Tickers {
    const val MAX = 10
    private val pattern = Regex("^[A-Z0-9][A-Z0-9.\\-^=]{0,14}$")

    data class Parsed(val valid: List<String>, val invalid: List<String>)

    fun parse(text: String): Parsed {
        val parts = text.split(',', ' ', '\n', '\t', ';').map { it.trim().uppercase() }.filter { it.isNotEmpty() }
        val valid = parts.filter { pattern.matches(it) }.distinct()
        val invalid = parts.filterNot { pattern.matches(it) }.distinct()
        return Parsed(valid, invalid)
    }
}
