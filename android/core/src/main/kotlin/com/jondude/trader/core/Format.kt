package com.jondude.trader.core

import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToLong

/** Number formatting shared by every screen, matching the terminal scorecard. */
object Format {
    private const val DASH = "–"

    fun pct(v: Double?, digits: Int = 1): String =
        if (v == null || v.isNaN()) DASH else String.format(Locale.US, "%.${digits}f%%", v * 100)

    fun signedPct(v: Double?, digits: Int = 1): String =
        if (v == null || v.isNaN()) DASH else String.format(Locale.US, "%+.${digits}f%%", v * 100)

    fun num(v: Double?, digits: Int = 2): String =
        if (v == null || v.isNaN()) DASH else String.format(Locale.US, "%.${digits}f", v)

    fun int(v: Double?): String =
        if (v == null || v.isNaN()) DASH else String.format(Locale.US, "%,d", v.roundToLong())

    fun money(v: Double?): String =
        if (v == null || v.isNaN()) DASH else "$" + String.format(Locale.US, "%,d", v.roundToLong())

    /** "$1,234.56": for the paper account, where the cents are the story. */
    fun moneyExact(v: Double?): String =
        if (v == null || v.isNaN()) DASH else "$" + String.format(Locale.US, "%,.2f", v)

    /** "+$12.30" / "-$4.05": a gain or loss with its sign showing. */
    fun signedMoney(v: Double?): String =
        if (v == null || v.isNaN()) {
            DASH
        } else {
            (if (v < 0) "-$" else "+$") + String.format(Locale.US, "%,.2f", abs(v))
        }

    /** "3", "2.5", "0.125": share counts with no trailing zeros. */
    fun shares(v: Double?): String =
        if (v == null || v.isNaN()) {
            DASH
        } else {
            java.math.BigDecimal.valueOf(v).stripTrailingZeros().toPlainString()
        }

    /** $1.2M, $85.3k, $940: for chart axes where space is tight. */
    fun compactMoney(v: Double): String {
        val a = abs(v)
        return when {
            a >= 1e9 -> String.format(Locale.US, "$%.1fB", v / 1e9)
            a >= 1e6 -> String.format(Locale.US, "$%.1fM", v / 1e6)
            a >= 1e3 -> String.format(Locale.US, "$%.0fk", v / 1e3)
            else -> String.format(Locale.US, "$%.0f", v)
        }
    }

    private val monthYear = DateTimeFormatter.ofPattern("MMM yyyy", Locale.US)
    private val dayMonthYear = DateTimeFormatter.ofPattern("MMM d, yyyy", Locale.US)
    private val dayMonthTime = DateTimeFormatter.ofPattern("MMM d, h:mm a", Locale.US)

    /** "2019-12-31" → "Dec 2019". Unparseable text is returned as is. */
    fun monthYear(isoDate: String): String = parseDate(isoDate)?.format(monthYear) ?: isoDate

    /** "2019-12-31" → "Dec 31, 2019". */
    fun day(isoDate: String): String = parseDate(isoDate)?.format(dayMonthYear) ?: isoDate

    /** "1993-02-01" to "2019-12-31" → "Feb 1993 – Dec 2019". */
    fun period(start: String, end: String): String = "${monthYear(start)} – ${monthYear(end)}"

    /** A UTC timestamp shown in the phone's own time zone, e.g. "Dec 13, 5:42 PM". */
    fun localTime(isoTimestamp: String, zone: ZoneId = ZoneId.systemDefault()): String =
        try {
            OffsetDateTime.parse(isoTimestamp).atZoneSameInstant(zone).format(dayMonthTime)
        } catch (e: DateTimeParseException) {
            isoTimestamp
        }

    fun parseDate(isoDate: String): LocalDate? =
        try {
            LocalDate.parse(isoDate.take(10))
        } catch (e: DateTimeParseException) {
            null
        }

    /** Strategy settings as plain text: "lookback 200, band 0". */
    fun settings(params: Map<String, Any?>): String =
        params.entries.joinToString(", ") { (k, v) -> "$k ${plain(v)}" }

    private fun plain(v: Any?): String {
        val text = v.toString().trim('"')
        return if (text.endsWith(".0")) text.dropLast(2) else text
    }
}

/** How a scorecard row is shown and which direction counts as better. */
enum class Kind { PCT, NUM1, NUM2, INT, MONEY }

data class MetricRow(
    val key: String,
    val label: String,
    val kind: Kind,
    /** True when bigger is better, false when smaller is, null when it isn't a contest. */
    val higherIsBetter: Boolean?,
    val get: (Metrics) -> Double?,
) {
    fun format(m: Metrics): String = format(get(m))

    fun format(v: Double?): String = when (kind) {
        Kind.PCT -> Format.pct(v)
        Kind.NUM1 -> Format.num(v, 1)
        Kind.NUM2 -> Format.num(v, 2)
        Kind.INT -> Format.int(v)
        Kind.MONEY -> Format.money(v)
    }

    /** Does [a] beat [b] on this row? Null when either is missing or it isn't a contest. */
    fun beats(a: Metrics, b: Metrics): Boolean? {
        val hib = higherIsBetter ?: return null
        val x = get(a) ?: return null
        val y = get(b) ?: return null
        if (x.isNaN() || y.isNaN()) return null
        return if (hib) x > y else x < y
    }
}

/** The same rows, in the same order, as the terminal scorecard (`trader.report.ROWS`). */
object Scorecard {
    val rows: List<MetricRow> = listOf(
        MetricRow("total_return", "Total return", Kind.PCT, null) { it.totalReturn },
        MetricRow("cagr", "Yearly growth (CAGR)", Kind.PCT, true) { it.cagr },
        MetricRow("volatility", "Volatility (yearly)", Kind.PCT, false) { it.volatility },
        MetricRow("sharpe", "Sharpe", Kind.NUM2, true) { it.sharpe },
        MetricRow("sortino", "Sortino", Kind.NUM2, true) { it.sortino },
        MetricRow("max_drawdown", "Max drawdown", Kind.PCT, true) { it.maxDrawdown },
        MetricRow("max_drawdown_days", "Longest drawdown (days)", Kind.INT, null) {
            it.maxDrawdownDays
        },
        MetricRow("calmar", "Calmar", Kind.NUM2, true) { it.calmar },
        MetricRow("exposure", "Time in market", Kind.PCT, null) { it.exposure },
        MetricRow("orders", "Orders", Kind.INT, null) { it.orders },
        MetricRow("turnover_per_year", "Turnover per year", Kind.NUM2, null) { it.turnoverPerYear },
        MetricRow("costs_paid", "Costs paid", Kind.MONEY, null) { it.costsPaid },
        MetricRow("final_equity", "Ending value", Kind.MONEY, null) { it.finalEquity },
        MetricRow("psr", "Chance Sharpe > 0 (PSR)", Kind.PCT, null) { it.psr },
        MetricRow("dsr", "Sharpe > 0 after all tries (DSR)", Kind.PCT, null) { it.dsr },
    )

    fun row(key: String): MetricRow = rows.first { it.key == key }

    /** The headline measures the verdict compares, at double costs vs buy-and-hold. */
    val headline: List<String> = listOf("cagr", "sharpe", "max_drawdown")

    /** Which headline-and-risk rows the strategy wins at double costs. */
    fun winsAtDoubleCosts(run: Run): List<MetricRow> =
        rows.filter { it.beats(run.columns.strategy2x, run.columns.buyAndHold) == true }
}
