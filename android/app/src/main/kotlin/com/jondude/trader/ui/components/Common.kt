package com.jondude.trader.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.jondude.trader.core.Format
import com.jondude.trader.core.MetricRow
import com.jondude.trader.core.Run
import com.jondude.trader.core.Scorecard
import com.jondude.trader.ui.theme.Figures
import com.jondude.trader.ui.theme.Palette

val PanelShape = RoundedCornerShape(14.dp)

/** A raised block on the ink background. */
@Composable
fun Panel(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier
            .fillMaxWidth()
            .clip(PanelShape)
            .background(Palette.Surface)
            .padding(16.dp),
        content = content,
    )
}

/** A heading that starts a part of a screen. */
@Composable
fun SectionTitle(text: String, modifier: Modifier = Modifier) {
    Text(
        text,
        modifier = modifier.padding(top = 20.dp, bottom = 8.dp),
        style = MaterialTheme.typography.titleLarge,
        color = Palette.Text,
    )
}

@Composable
fun Muted(text: String, modifier: Modifier = Modifier, color: Color = Palette.Muted) {
    Text(text, modifier = modifier, style = MaterialTheme.typography.bodyMedium, color = color)
}

/** A small round mark before a status line. */
@Composable
fun Dot(color: Color, modifier: Modifier = Modifier) {
    Box(modifier.size(9.dp).clip(CircleShape).background(color))
}

/** A problem worth reading, in coral. */
@Composable
fun ErrorNote(text: String, modifier: Modifier = Modifier) {
    Row(modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
        Dot(Palette.Coral, Modifier.padding(top = 6.dp))
        Spacer(Modifier.width(10.dp))
        Text(text, style = MaterialTheme.typography.bodyMedium, color = Palette.Coral)
    }
}

/** "Backtest research period" style names for the splits the app can run. */
fun periodName(split: String): String = when (split) {
    "research" -> "Research period"
    "train" -> "Training period"
    "validation" -> "Validation period"
    "test" -> "Locked test period"
    else -> split.replaceFirstChar { it.uppercase() }
}

/** "Backtest of sma_trend (lookback 200, band 0) on SPY and TLT". */
fun runDescription(run: Run): String {
    val what = if (run.isWalkForward) "Walk-forward" else "Backtest"
    val settings = if (run.isWalkForward) "" else run.params.takeIf { it.isNotEmpty() }?.let { " (${Format.settings(it)})" }.orEmpty()
    return "$what of ${run.strategy}$settings on ${joinNames(run.tickers)}"
}

fun joinNames(items: List<String>): String = when (items.size) {
    0 -> ""
    1 -> items[0]
    2 -> "${items[0]} and ${items[1]}"
    else -> items.dropLast(1).joinToString(", ") + " and " + items.last()
}

/**
 * The three numbers that matter most, at double costs against buy-and-hold,
 * coloured by which side is ahead.
 */
@Composable
fun HeadlineFigures(run: Run, modifier: Modifier = Modifier) {
    Row(modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        for (key in Scorecard.headline) {
            val row = Scorecard.row(key)
            val wins = row.beats(run.columns.strategy2x, run.columns.buyAndHold)
            Column(Modifier.weight(1f)) {
                Text(shortLabel(key), style = MaterialTheme.typography.labelMedium, color = Palette.Faint)
                Text(
                    row.format(run.columns.strategy2x),
                    style = Figures.merge(MaterialTheme.typography.titleSmall),
                    color = when (wins) {
                        true -> Palette.Sage
                        false -> Palette.Coral
                        null -> Palette.Text
                    },
                )
                Text(
                    "vs ${row.format(run.columns.buyAndHold)}",
                    style = Figures.merge(MaterialTheme.typography.bodySmall),
                    color = Palette.Sky,
                )
            }
        }
    }
}

private fun shortLabel(key: String) = when (key) {
    "cagr" -> "Yearly growth"
    "sharpe" -> "Sharpe"
    "max_drawdown" -> "Worst drop"
    else -> Scorecard.row(key).label
}

/** "Beats buy-and-hold on 2 of 3 at double costs". */
fun headlineSummary(run: Run): String {
    val results = Scorecard.headline.mapNotNull { Scorecard.row(it).beats(run.columns.strategy2x, run.columns.buyAndHold) }
    val wins = results.count { it }
    return when {
        results.isEmpty() -> "Not enough data to compare"
        wins == results.size -> "Ahead of buy-and-hold on all ${results.size}, even at double costs"
        wins == 0 -> "Behind buy-and-hold on all ${results.size} at double costs"
        else -> "Ahead of buy-and-hold on $wins of ${results.size} at double costs"
    }
}

/**
 * The full scorecard: the strategy, the same strategy at double costs, and
 * buy-and-hold. A double-costs number turns green when it beats buy-and-hold.
 */
@Composable
fun ScorecardTable(run: Run, modifier: Modifier = Modifier) {
    Column(modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
            Spacer(Modifier.weight(1.5f))
            Header("Strategy", Palette.Brass)
            Header("Double costs", Palette.BrassPale)
            Header("Buy and hold", Palette.Sky)
        }
        HorizontalDivider(color = Palette.Rule)
        for (row in Scorecard.rows) {
            ScoreRow(row, run)
        }
    }
}

@Composable
private fun androidx.compose.foundation.layout.RowScope.Header(text: String, color: Color) {
    Text(
        text,
        modifier = Modifier.weight(1f),
        style = MaterialTheme.typography.labelMedium,
        color = color,
        textAlign = TextAlign.End,
    )
}

@Composable
private fun ScoreRow(row: MetricRow, run: Run) {
    val c = run.columns
    val wins = row.beats(c.strategy2x, c.buyAndHold)
    Row(Modifier.fillMaxWidth().padding(vertical = 7.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(row.label, Modifier.weight(1.5f), style = MaterialTheme.typography.bodySmall, color = Palette.Muted)
        Cell(row.format(c.strategy), Palette.Text)
        Cell(
            row.format(c.strategy2x),
            when (wins) {
                true -> Palette.Sage
                false -> Palette.Coral
                null -> Palette.Text
            },
            bold = wins != null,
        )
        Cell(row.format(c.buyAndHold), Palette.Text)
    }
    HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
}

@Composable
private fun androidx.compose.foundation.layout.RowScope.Cell(text: String, color: Color, bold: Boolean = false) {
    Text(
        text,
        modifier = Modifier.weight(1f),
        style = Figures.merge(MaterialTheme.typography.bodySmall).copy(fontWeight = if (bold) FontWeight.Medium else FontWeight.Normal),
        color = color,
        textAlign = TextAlign.End,
        maxLines = 1,
    )
}

@Composable
fun VSpace(h: Int) = Spacer(Modifier.height(h.dp))
