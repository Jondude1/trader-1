package com.jondude.trader.ui.screens

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.jondude.trader.core.Format
import com.jondude.trader.core.Run
import com.jondude.trader.core.Series
import com.jondude.trader.ui.components.ChartKey
import com.jondude.trader.ui.components.DrawdownChart
import com.jondude.trader.ui.components.EquityChart
import com.jondude.trader.ui.components.Muted
import com.jondude.trader.ui.components.Panel
import com.jondude.trader.ui.components.ScorecardTable
import com.jondude.trader.ui.components.SectionTitle
import com.jondude.trader.ui.components.VSpace
import com.jondude.trader.ui.components.periodName
import com.jondude.trader.ui.components.runDescription
import com.jondude.trader.ui.theme.Figures
import com.jondude.trader.ui.theme.Palette

/** One run in full: the curve, the drops, the scorecard and what was assumed. */
@Composable
fun RunDetailContent(
    run: Run,
    mine: Boolean,
    onForget: () -> Unit,
    modifier: Modifier = Modifier,
    initialLogScale: Boolean = true,
) {
    var logScale by rememberSaveable(run.id) { mutableStateOf(initialLogScale) }
    var selected by remember(run.id) { mutableStateOf<Int?>(null) }
    Column(
        modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(bottom = 32.dp),
    ) {
        Text(run.title, style = MaterialTheme.typography.headlineMedium)
        VSpace(4)
        Muted(runDescription(run))
        Muted("${periodName(run.split)}, ${Format.period(run.columns.strategy.start, run.columns.strategy.end)}")

        if (run.verdict.isNotEmpty()) {
            VSpace(16)
            Panel {
                run.verdict.forEachIndexed { i, line ->
                    if (i > 0) VSpace(8)
                    Text(line, style = MaterialTheme.typography.bodyMedium)
                }
            }
        }

        SectionTitle("Growth")
        Readout(run, selected)
        VSpace(6)
        EquityChart(run.curve, logScale = logScale, selected = selected, onSelect = { selected = it })
        VSpace(8)
        Row(verticalAlignment = Alignment.CenterVertically) {
            ChartKey(Modifier.weight(1f))
            Text("Log", style = MaterialTheme.typography.labelMedium, color = Palette.Muted)
            Spacer(Modifier.width(6.dp))
            Switch(
                checked = logScale,
                onCheckedChange = { logScale = it },
                colors = SwitchDefaults.colors(checkedTrackColor = Palette.Brass, checkedThumbColor = Palette.Ink),
            )
        }
        Muted(
            if (logScale) {
                "Log scale: equal slopes mean equal yearly growth, early years or late."
            } else {
                "Plain dollars: later years look bigger because the account is bigger."
            },
            color = Palette.Faint,
        )

        SectionTitle("Drops from the last high")
        DrawdownChart(run.curve, run.capital, selected = selected, onSelect = { selected = it })
        VSpace(8)
        ChartKey(drawdown = true)

        SectionTitle("Scorecard")
        Muted(
            "A double-costs number is green when it beats buy-and-hold and red when it doesn't. " +
                "That column is the honest one.",
            color = Palette.Faint,
        )
        VSpace(10)
        ScorecardTable(run)

        if (run.windows.isNotEmpty()) {
            SectionTitle("Walk-forward windows")
            Muted(
                "Each window picks its settings on the training years, then trades the next stretch unseen.",
                color = Palette.Faint,
            )
            VSpace(8)
            run.windows.forEach { w ->
                Row(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text("Traded ${Format.period(w.testStart, w.testEnd)}", style = MaterialTheme.typography.bodyMedium)
                        Text(
                            "Picked on ${Format.period(w.trainStart, w.trainEnd)}",
                            style = MaterialTheme.typography.bodySmall,
                            color = Palette.Muted,
                        )
                    }
                    Text(
                        Format.settings(w.chosen),
                        style = Figures.merge(MaterialTheme.typography.bodySmall),
                        color = Palette.Brass,
                    )
                }
                HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
            }
        }

        SectionTitle("Assumptions")
        Fact("Pretend starting amount", Format.money(run.capital))
        Fact("Half the bid-ask spread", bps(run.costs["half_spread_bps"]))
        Fact("Slippage", bps(run.costs["slippage_bps"]))
        Fact("Commission", bps(run.costs["commission_bps"]))
        Fact("Fee per order", Format.money(run.costs["fee_per_order"]))
        Fact("Fills", "Next day's open")
        if (run.source.isNotEmpty()) Fact("Prices from", run.source.replaceFirstChar { it.uppercase() })
        if (run.ranAt.isNotEmpty()) Fact("Ran", Format.localTime(run.ranAt))
        Fact("In the research log", if (run.logged) "Yes" else "No, published runs aren't logged")

        if (run.note.isNotBlank()) {
            SectionTitle("What this run was testing")
            Text(run.note, style = MaterialTheme.typography.bodyLarge)
        }

        if (mine) {
            VSpace(24)
            TextButton(onClick = onForget) { Text("Remove from this phone", color = Palette.Coral) }
            Muted("It stays in the research log on Nexus.", color = Palette.Faint)
        }
    }
}

@Composable
private fun Readout(run: Run, selected: Int?) {
    val i = (selected ?: (run.curve.size - 1)).coerceAtLeast(0)
    if (run.curve.size == 0) return
    val growth = Series.rebase(run.curve.strategy)
    val bh = Series.rebase(run.curve.buyAndHold)
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Bottom) {
        Column(Modifier.weight(1f)) {
            Text(Format.money(run.curve.strategy[i]), style = Figures.merge(MaterialTheme.typography.titleLarge), color = Palette.Brass)
            Text(
                "${Format.signedPct(growth[i] - 1, 0)} strategy, ${Format.signedPct(bh[i] - 1, 0)} buy and hold",
                style = Figures.merge(MaterialTheme.typography.bodySmall),
                color = Palette.Muted,
            )
        }
        Text(Format.day(run.curve.dates[i]), style = MaterialTheme.typography.labelMedium, color = Palette.Faint)
    }
}

@Composable
private fun Fact(label: String, value: String) {
    Row(Modifier.fillMaxWidth().padding(vertical = 5.dp)) {
        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, color = Palette.Muted)
        Text(value, style = Figures.merge(MaterialTheme.typography.bodyMedium))
    }
}

private fun bps(v: Double?): String = when {
    v == null -> "–"
    v == 0.0 -> "None"
    else -> "${Format.num(v, if (v == Math.floor(v)) 0 else 1)} bp"
}
