package com.jondude.trader.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.jondude.trader.core.Format
import com.jondude.trader.core.RunForm
import com.jondude.trader.core.SplitDates
import com.jondude.trader.core.StrategyInfo
import com.jondude.trader.ui.NewRunState
import com.jondude.trader.ui.components.ErrorNote
import com.jondude.trader.ui.components.Muted
import com.jondude.trader.ui.components.Panel
import com.jondude.trader.ui.components.SectionTitle
import com.jondude.trader.ui.components.VSpace
import com.jondude.trader.ui.theme.Palette

/** Ask Nexus for a new backtest or walk-forward. The test period is never on offer. */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun NewRunContent(
    state: NewRunState,
    nexusConfigured: Boolean,
    fallbackSplits: SplitDates?,
    onOpenSettings: () -> Unit,
    onRetry: () -> Unit,
    onKind: (String) -> Unit,
    onStrategy: (StrategyInfo) -> Unit,
    onEdit: ((RunForm) -> RunForm) -> Unit,
    onRun: () -> Unit,
    modifier: Modifier = Modifier,
) {
    if (!nexusConfigured) {
        SetUpNexus(onOpenSettings, modifier)
        return
    }
    if (state.strategies.isEmpty()) {
        Column(modifier.fillMaxSize().padding(24.dp), verticalArrangement = Arrangement.Center) {
            if (state.loadingStrategies || state.connectError == null) {
                CircularProgressIndicator(color = Palette.Brass, modifier = Modifier.size(28.dp))
                VSpace(16)
                Muted("Asking Nexus which strategies it has.")
            } else {
                Text("Nexus didn't answer", style = MaterialTheme.typography.headlineSmall)
                VSpace(10)
                ErrorNote(state.connectError)
                VSpace(20)
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Button(onClick = onRetry) { Text("Try again") }
                    OutlinedButton(onClick = onOpenSettings) { Text("Open settings") }
                }
            }
        }
        return
    }

    val form = state.form
    val walk = form.kind == "walkforward"
    val splits = state.health?.splits ?: fallbackSplits
    Column(
        modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .imePadding()
            .padding(horizontal = 16.dp)
            .padding(bottom = 32.dp),
    ) {
        SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth().padding(top = 8.dp)) {
            listOf("backtest" to "Backtest", "walkforward" to "Walk-forward").forEachIndexed { i, (key, label) ->
                SegmentedButton(
                    selected = form.kind == key,
                    onClick = { onKind(key) },
                    shape = SegmentedButtonDefaults.itemShape(index = i, count = 2),
                    colors = SegmentedButtonDefaults.colors(
                        activeContainerColor = Palette.Brass.copy(alpha = 0.18f),
                        activeContentColor = Palette.Brass,
                        activeBorderColor = Palette.Brass,
                    ),
                ) { Text(label) }
            }
        }
        VSpace(8)
        Muted(
            if (walk) {
                "Picks the best settings on a few years, trades the next year unseen, then rolls forward. " +
                    "The fairest test of an idea with knobs."
            } else {
                "Trades one set of settings over the whole period."
            },
            color = Palette.Faint,
        )

        SectionTitle("What to trade")
        OutlinedTextField(
            value = form.tickers,
            onValueChange = { v -> onEdit { it.copy(tickers = v) } },
            label = { Text("Tickers") },
            supportingText = { Text("Up to 10, separated by commas.") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Characters),
            modifier = Modifier.fillMaxWidth(),
        )

        SectionTitle("Strategy")
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            state.strategies.forEach { s ->
                FilterChip(
                    selected = s.name == form.strategy,
                    onClick = { onStrategy(s) },
                    label = { Text(s.name) },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = Palette.Brass.copy(alpha = 0.18f),
                        selectedLabelColor = Palette.Brass,
                    ),
                )
            }
        }
        state.strategies.firstOrNull { it.name == form.strategy }?.summary?.takeIf { it.isNotBlank() }?.let {
            VSpace(4)
            Muted(it)
        }
        if (form.settings.isNotEmpty()) {
            VSpace(12)
            form.settings.forEach { (name, value) ->
                OutlinedTextField(
                    value = value,
                    onValueChange = { v -> onEdit { f -> f.copy(settings = f.settings + (name to v)) } },
                    label = { Text(name) },
                    supportingText = {
                        Text(if (walk) "Values to choose from, separated by commas" else "Leave blank for the default")
                    },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = if (walk) KeyboardType.Text else KeyboardType.Decimal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        if (walk) {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                NumberField("Years to pick on", form.trainYears, Modifier.weight(1f)) { v -> onEdit { it.copy(trainYears = v) } }
                NumberField("Years to trade", form.testYears, Modifier.weight(1f)) { v -> onEdit { it.copy(testYears = v) } }
            }
        }

        SectionTitle("Period")
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            RunForm.PERIODS.forEach { p ->
                FilterChip(
                    selected = form.split == p,
                    onClick = { onEdit { it.copy(split = p) } },
                    label = { Text(periodChip(p)) },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = Palette.Sky.copy(alpha = 0.18f),
                        selectedLabelColor = Palette.Sky,
                    ),
                )
            }
        }
        VSpace(4)
        Muted(periodHelp(form.split, splits), color = Palette.Faint)

        SectionTitle("Money and costs")
        NumberField("Pretend starting amount", form.capital, Modifier.fillMaxWidth(), prefix = "$") { v ->
            onEdit { it.copy(capital = v) }
        }
        Muted("Sets the size of the simulation only. No real money is involved anywhere in this app.", color = Palette.Faint)
        VSpace(8)
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            NumberField("Half spread (bp)", form.halfSpreadBps, Modifier.weight(1f)) { v -> onEdit { it.copy(halfSpreadBps = v) } }
            NumberField("Slippage (bp)", form.slippageBps, Modifier.weight(1f)) { v -> onEdit { it.copy(slippageBps = v) } }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            NumberField("Commission (bp)", form.commissionBps, Modifier.weight(1f)) { v -> onEdit { it.copy(commissionBps = v) } }
            NumberField("Fee per order", form.feePerOrder, Modifier.weight(1f), prefix = "$") { v -> onEdit { it.copy(feePerOrder = v) } }
        }
        Muted("Every run is also scored with these costs doubled, because real trading usually costs more than planned.", color = Palette.Faint)

        SectionTitle("What are you testing?")
        OutlinedTextField(
            value = form.note,
            onValueChange = { v -> onEdit { it.copy(note = v.take(500)) } },
            placeholder = { Text("Trend following should cut the 2008 drop") },
            supportingText = { Text("Saved in the research log with the result.") },
            minLines = 2,
            modifier = Modifier.fillMaxWidth(),
        )

        VSpace(16)
        if (state.problems.isNotEmpty()) {
            Panel {
                state.problems.forEachIndexed { i, p ->
                    if (i > 0) VSpace(6)
                    ErrorNote(p)
                }
            }
            VSpace(12)
        }
        state.runError?.let {
            ErrorNote(it)
            VSpace(12)
        }
        Button(
            onClick = onRun,
            enabled = !state.running,
            modifier = Modifier.fillMaxWidth(),
        ) {
            if (state.running) {
                CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = Palette.Ink)
                Spacer(Modifier.width(10.dp))
                Text("Running on Nexus")
            } else {
                Text(if (walk) "Run walk-forward" else "Run backtest")
            }
        }
        if (state.running) {
            VSpace(8)
            Muted("A walk-forward can take a minute or two.", color = Palette.Faint)
        }
    }
}

@Composable
private fun NumberField(
    label: String,
    value: String,
    modifier: Modifier,
    prefix: String? = null,
    onChange: (String) -> Unit,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        label = { Text(label) },
        prefix = if (prefix != null) {
            { Text(prefix) }
        } else {
            null
        },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
        modifier = modifier.padding(bottom = 8.dp),
    )
}

private fun periodChip(split: String) = when (split) {
    "research" -> "Research"
    "train" -> "Training"
    "validation" -> "Validation"
    else -> split
}

private fun periodHelp(split: String, s: SplitDates?): String {
    val test = s?.testStart?.let { Format.day(it) } ?: "the test date"
    val valid = s?.validationStart?.let { Format.day(it) } ?: "the validation date"
    return when (split) {
        "train" -> "Everything before $valid. Explore freely here."
        "validation" -> "From $valid until $test. Check an idea here once it's settled, not while tuning it."
        else -> "Everything before $test: training and validation together."
    } + " The locked test period from $test is never available here."
}

@Composable
private fun SetUpNexus(onOpenSettings: () -> Unit, modifier: Modifier) {
    Column(modifier.fillMaxSize().padding(24.dp), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.Start) {
        Text("New runs happen on Nexus", style = MaterialTheme.typography.headlineSmall)
        VSpace(10)
        Muted(
            "The phone asks the backtester on Nexus to run the numbers, over Tailscale. " +
                "Start the trader service there, then add its address in Settings.",
        )
        VSpace(20)
        Button(onClick = onOpenSettings) { Text("Set up Nexus") }
    }
}
