package com.jondude.trader.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.jondude.trader.core.Format
import com.jondude.trader.core.ResultsBundle
import com.jondude.trader.core.Run
import com.jondude.trader.store.ResultsState
import com.jondude.trader.ui.components.ChartKey
import com.jondude.trader.ui.components.Dot
import com.jondude.trader.ui.components.EquityChart
import com.jondude.trader.ui.components.ErrorNote
import com.jondude.trader.ui.components.HeadlineFigures
import com.jondude.trader.ui.components.Muted
import com.jondude.trader.ui.components.Panel
import com.jondude.trader.ui.components.SectionTitle
import com.jondude.trader.ui.components.Sparkline
import com.jondude.trader.ui.components.VSpace
import com.jondude.trader.ui.components.headlineSummary
import com.jondude.trader.ui.components.joinNames
import com.jondude.trader.ui.components.periodName
import com.jondude.trader.ui.theme.Palette

/** Home: the latest published results, then the runs started from this phone. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ResultsContent(
    state: ResultsState,
    myRuns: List<Run>,
    onOpen: (String) -> Unit,
    onRefresh: () -> Unit,
    modifier: Modifier = Modifier,
) {
    PullToRefreshBox(isRefreshing = state.refreshing, onRefresh = onRefresh, modifier = modifier.fillMaxSize()) {
        val bundle = state.bundle
        if (bundle == null) {
            EmptyResults(state, onRefresh)
            return@PullToRefreshBox
        }
        val hero = bundle.runs.firstOrNull()
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 4.dp, 16.dp, 32.dp)) {
            item { StatusPanel(bundle, state.error) }
            if (hero != null) {
                item { HeroRun(hero, onOpen) }
            }
            if (bundle.runs.size > 1) {
                item { SectionTitle("Published runs") }
                items(bundle.runs.drop(1), key = { "p-" + it.id }) { RunRow(it, onOpen) }
            }
            if (myRuns.isNotEmpty()) {
                item { SectionTitle("Your runs") }
                items(myRuns, key = { "m-" + it.id }) { RunRow(it, onOpen) }
            }
            item { LockedNote(bundle) }
        }
    }
}

@Composable
private fun EmptyResults(state: ResultsState, onRefresh: () -> Unit) {
    Column(
        Modifier.fillMaxSize().padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.Start,
    ) {
        Text("No results on this phone yet", style = MaterialTheme.typography.headlineSmall)
        VSpace(8)
        Muted(
            if (state.refreshing) {
                "Fetching the latest backtest results from GitHub."
            } else {
                "Each weekday evening GitHub runs the backtests on fresh prices and publishes the results here."
            },
        )
        state.error?.let {
            VSpace(16)
            ErrorNote(it)
        }
        if (!state.refreshing) {
            VSpace(20)
            OutlinedButton(onClick = onRefresh) { Text("Try again") }
        }
    }
}

@Composable
private fun StatusPanel(bundle: ResultsBundle, error: String?) {
    val check = bundle.selfcheck
    Panel(Modifier.padding(top = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Dot(if (check?.ok == false) Palette.Coral else Palette.Sage)
            Spacer(Modifier.width(10.dp))
            Text(
                when {
                    check == null -> "Results published"
                    check.ok -> "Engine checks passed"
                    else -> "An engine check failed"
                },
                style = MaterialTheme.typography.titleMedium,
            )
        }
        VSpace(6)
        val through = bundle.data?.last?.let { "Prices through ${Format.day(it)}" } ?: "Prices loaded"
        val source = sourceName(bundle.source)?.let { " from $it" }.orEmpty()
        Muted("$through$source. Published ${Format.localTime(bundle.generatedAt)}.")
        if (check != null && !check.ok) {
            VSpace(6)
            val bad = check.strategies.filterNot { it.causal }
            Muted(
                if (bad.isEmpty()) {
                    "The engine no longer matches the hand-worked example. Treat these numbers as suspect until it's fixed."
                } else {
                    "${joinNames(bad.map { it.name })} looked at future prices. Treat these numbers as suspect until it's fixed."
                },
                color = Palette.Coral,
            )
        }
        if (error != null) {
            VSpace(10)
            ErrorNote("Showing the copy saved on this phone. $error")
        }
    }
}

private fun sourceName(source: String): String? = when (source) {
    "yahoo" -> "Yahoo Finance"
    "stooq" -> "Stooq"
    "" -> null
    else -> source
}

/** The first published run, drawn large: the whole question in one picture. */
@Composable
private fun HeroRun(run: Run, onOpen: (String) -> Unit) {
    var selected by remember(run.id) { mutableStateOf<Int?>(null) }
    Column(Modifier.padding(top = 20.dp)) {
        Text(run.title, style = MaterialTheme.typography.headlineSmall, modifier = Modifier.clickable { onOpen(run.id) })
        VSpace(2)
        Muted("${periodName(run.split)}, ${Format.period(run.columns.strategy.start, run.columns.strategy.end)}")
        VSpace(12)
        val i = selected ?: (run.curve.size - 1)
        if (i >= 0) {
            Row(verticalAlignment = Alignment.Bottom) {
                Text(
                    Format.money(run.curve.strategy[i]),
                    style = com.jondude.trader.ui.theme.Figures.merge(MaterialTheme.typography.titleLarge),
                    color = Palette.Brass,
                )
                Spacer(Modifier.width(10.dp))
                Text(
                    "vs ${Format.money(run.curve.buyAndHold[i])} holding",
                    style = com.jondude.trader.ui.theme.Figures.merge(MaterialTheme.typography.bodyMedium),
                    color = Palette.Sky,
                )
                Spacer(Modifier.weight(1f))
                Text(Format.day(run.curve.dates[i]), style = MaterialTheme.typography.labelMedium, color = Palette.Faint)
            }
        }
        VSpace(6)
        EquityChart(run.curve, logScale = true, selected = selected, onSelect = { selected = it })
        VSpace(8)
        ChartKey()
        VSpace(14)
        Panel(Modifier.clickable { onOpen(run.id) }) {
            Text(headlineSummary(run), style = MaterialTheme.typography.titleSmall)
            VSpace(10)
            HeadlineFigures(run)
            VSpace(10)
            Text("See the full scorecard", style = MaterialTheme.typography.labelLarge, color = Palette.Brass)
        }
    }
}

/** One run in a list, like a line in a lab notebook. */
@Composable
fun RunRow(run: Run, onOpen: (String) -> Unit, modifier: Modifier = Modifier) {
    Panel(modifier.padding(bottom = 10.dp).clickable { onOpen(run.id) }) {
        Row(verticalAlignment = Alignment.Top) {
            Column(Modifier.weight(1f)) {
                Text(run.title, style = MaterialTheme.typography.titleMedium)
                VSpace(2)
                Text(
                    "${if (run.isWalkForward) "Walk-forward" else "Backtest"}, ${
                        Format.period(run.columns.strategy.start, run.columns.strategy.end)
                    }",
                    style = MaterialTheme.typography.bodySmall,
                    color = Palette.Muted,
                )
            }
            Spacer(Modifier.width(12.dp))
            Box(Modifier.size(width = 84.dp, height = 36.dp)) { Sparkline(run.curve, Modifier.fillMaxSize()) }
        }
        VSpace(12)
        HeadlineFigures(run)
    }
}

@Composable
private fun LockedNote(bundle: ResultsBundle) {
    Row(Modifier.fillMaxWidth().padding(top = 24.dp), verticalAlignment = Alignment.Top) {
        Icon(Icons.Filled.Lock, contentDescription = null, tint = Palette.Faint, modifier = Modifier.size(16.dp).padding(top = 2.dp))
        Spacer(Modifier.width(10.dp))
        Column {
            Muted(
                "Prices from ${Format.day(bundle.splits.testStart)} on are the locked test period. " +
                    "The app never runs them, so they stay a fair final exam.",
                color = Palette.Faint,
            )
            if (bundle.log.runs > 0) {
                VSpace(6)
                Muted(
                    "Research log so far: ${bundle.log.runs} runs and ${bundle.log.variants} variants tried.",
                    color = Palette.Faint,
                )
            }
        }
    }
}
