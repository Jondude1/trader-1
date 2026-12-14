package com.jondude.trader.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.jondude.trader.core.Format
import com.jondude.trader.core.LogEntry
import com.jondude.trader.core.LogSummary
import com.jondude.trader.ui.LiveLogState
import com.jondude.trader.ui.components.ErrorNote
import com.jondude.trader.ui.components.Muted
import com.jondude.trader.ui.components.Panel
import com.jondude.trader.ui.components.SectionTitle
import com.jondude.trader.ui.components.VSpace
import com.jondude.trader.ui.components.joinNames
import com.jondude.trader.ui.components.periodName
import com.jondude.trader.ui.theme.Figures
import com.jondude.trader.ui.theme.Palette
import kotlinx.serialization.json.JsonObject

/** Every idea tried so far. The count matters: each try makes a good result less convincing. */
@Composable
fun LogContent(
    published: LogSummary?,
    publishedAt: String?,
    live: LiveLogState,
    nexusConfigured: Boolean,
    onRefreshLive: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val log = live.log ?: published
    LazyColumn(modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 4.dp, 16.dp, 32.dp)) {
        item {
            Muted(
                when {
                    live.log != null -> "Straight from Nexus."
                    publishedAt != null -> "As published ${Format.localTime(publishedAt)}."
                    else -> "Nothing loaded yet."
                },
                color = Palette.Faint,
                modifier = Modifier.padding(top = 8.dp),
            )
            if (nexusConfigured && live.log == null) {
                VSpace(8)
                OutlinedButton(onClick = onRefreshLive, enabled = !live.loading) {
                    Text(if (live.loading) "Asking Nexus" else "Get the latest from Nexus")
                }
            }
            live.error?.let {
                VSpace(8)
                ErrorNote(it)
            }
        }
        if (log != null) {
            item {
                VSpace(12)
                Panel {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        Count(log.runs, "runs")
                        Count(log.variants, "variants tried")
                        Count(log.testUses, "test-period uses")
                    }
                    VSpace(12)
                    Muted(
                        "Every variant counts against the deflated Sharpe on the scorecard. " +
                            "Trying many ideas and keeping the best is how backtests fool people.",
                    )
                }
            }
            if (log.recent.isNotEmpty()) {
                item { SectionTitle("Latest entries") }
                items(log.recent) { Entry(it) }
            }
        }
    }
}

@Composable
private fun Count(n: Int, label: String) {
    Column {
        Text("$n", style = Figures.merge(MaterialTheme.typography.headlineSmall), color = Palette.Brass)
        Text(label, style = MaterialTheme.typography.labelMedium, color = Palette.Muted)
    }
}

@Composable
private fun Entry(e: LogEntry) {
    Column(Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
        Row {
            Text(
                listOfNotNull(e.strategy, settingsOf(e)).joinToString(" "),
                Modifier.weight(1f),
                style = MaterialTheme.typography.titleSmall,
            )
            e.time?.let { Text(Format.localTime(it), style = MaterialTheme.typography.labelMedium, color = Palette.Faint) }
        }
        val where = buildList {
            if (e.tickers.isNotEmpty()) add(joinNames(e.tickers))
            e.split?.let { add(periodName(it).lowercase()) }
            if (e.kind == "walkforward") add("walk-forward")
            if (e.via == "app") add("from the app")
        }
        Muted(where.joinToString(", ").replaceFirstChar { it.uppercase() }, color = Palette.Muted)
        if (e.sharpe != null) {
            Text(
                "Sharpe ${Format.num(e.sharpe)} vs ${Format.num(e.benchmarkSharpe)} holding, growth ${Format.pct(e.cagr)}, worst drop ${Format.pct(e.maxDrawdown)}",
                style = Figures.merge(MaterialTheme.typography.bodySmall),
                color = if ((e.sharpe ?: 0.0) > (e.benchmarkSharpe ?: Double.MAX_VALUE)) Palette.Sage else Palette.Text,
            )
        }
        if (e.note.isNotBlank()) {
            VSpace(2)
            Text(e.note, style = MaterialTheme.typography.bodySmall, color = Palette.Muted)
        }
    }
    HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
}

private fun settingsOf(e: LogEntry): String? {
    val p = e.params as? JsonObject ?: return null
    if (p.isEmpty()) return null
    return "(${Format.settings(p)})"
}
