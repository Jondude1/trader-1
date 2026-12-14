package com.jondude.trader.ui.screens

import androidx.compose.foundation.background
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import com.jondude.trader.core.Format
import com.jondude.trader.core.PaperLabBook
import com.jondude.trader.core.PaperLabPosition
import com.jondude.trader.core.PaperPosition
import com.jondude.trader.core.PaperScorecard
import com.jondude.trader.core.PaperScorecardLine
import com.jondude.trader.core.PaperScorecardVariant
import com.jondude.trader.core.PaperSnapshot
import com.jondude.trader.core.PaperTrade
import com.jondude.trader.core.labBookTitle
import com.jondude.trader.ui.LabBookState
import com.jondude.trader.ui.PaperState
import com.jondude.trader.ui.components.ErrorNote
import com.jondude.trader.ui.components.Muted
import com.jondude.trader.ui.components.Panel
import com.jondude.trader.ui.components.SectionTitle
import com.jondude.trader.ui.components.VSpace
import com.jondude.trader.ui.components.joinNames
import com.jondude.trader.ui.theme.Figures
import com.jondude.trader.ui.theme.Palette

/**
 * The front door: Hermes's paper account. Fake money only — it enters in
 * $50 and $100 taps, and Hermes trades it on its own schedule or on request.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PaperContent(
    state: PaperState,
    onRefresh: () -> Unit,
    onDeposit: (Int) -> Unit,
    onActNow: () -> Unit,
    onOpenLab: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    PullToRefreshBox(isRefreshing = state.loading, onRefresh = onRefresh, modifier = modifier.fillMaxSize()) {
        val snap = state.snapshot
        if (snap == null) {
            PaperEmpty(state, onRefresh)
            return@PullToRefreshBox
        }
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 4.dp, 16.dp, 32.dp)) {
            item { AccountPanel(snap) }
            item {
                DepositRow(state, onDeposit)
                state.error?.let {
                    VSpace(10)
                    ErrorNote(it)
                }
            }
            item { HermesPanel(state, snap, onActNow) }
            state.scorecard?.let { card ->
                item { ScorecardPanel(card, onOpenLab) }
            }
            item { SectionTitle("Positions") }
            if (snap.positions.isEmpty()) {
                item { Muted("No positions yet.") }
            } else {
                items(snap.positions, key = { it.ticker }) { PositionRow(it) }
            }
            item { SectionTitle("Trades") }
            if (state.trades.isEmpty()) {
                item {
                    Muted(
                        if (snap.depositsTotal == 0.0) {
                            "Add \$50 to give Hermes something to work with."
                        } else {
                            "Hermes hasn't traded yet."
                        },
                    )
                }
            } else {
                items(state.trades, key = { it.id.ifBlank { it.at + it.ticker + it.action } }) { TradeRow(it) }
            }
        }
    }
}

@Composable
private fun PaperEmpty(state: PaperState, onRefresh: () -> Unit) {
    val error = state.error
    Column(
        Modifier.fillMaxSize().padding(24.dp),
        verticalArrangement = Arrangement.Center,
    ) {
        when {
            state.loading || error == null -> {
                CircularProgressIndicator(color = Palette.Brass, modifier = Modifier.size(28.dp))
                VSpace(16)
                Muted("Asking Nexus about the paper account.")
            }
            else -> {
                Text("Nexus didn't answer", style = MaterialTheme.typography.headlineSmall)
                VSpace(10)
                ErrorNote(error)
                VSpace(20)
                Button(onClick = onRefresh) { Text("Try again") }
            }
        }
    }
}

/** The whole account in one block: what it's worth, and where the money sits. */
@Composable
private fun AccountPanel(snap: PaperSnapshot) {
    Panel(Modifier.padding(top = 8.dp)) {
        Muted("Paper account — fake money")
        VSpace(6)
        Text(
            Format.moneyExact(snap.totalValue),
            style = Figures.merge(MaterialTheme.typography.headlineMedium),
            color = Palette.Brass,
        )
        VSpace(14)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Stat("Cash", Format.moneyExact(snap.cash), Palette.Text)
            Stat("Invested", Format.moneyExact(snap.positionsValue), Palette.Text)
            val gain = snap.totalValue - snap.depositsTotal
            Stat(
                "Gain vs deposits",
                Format.signedMoney(gain) +
                    if (snap.depositsTotal > 0) " (${Format.signedPct(gain / snap.depositsTotal)})" else "",
                if (gain >= 0) Palette.Sage else Palette.Coral,
            )
        }
        snap.lastSession?.let { last ->
            VSpace(14)
            HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
            VSpace(10)
            Muted(
                "Last session ${Format.localTime(last.at)}" +
                    if (last.tradesMade > 0) {
                        " — ${last.tradesMade} trade${if (last.tradesMade == 1) "" else "s"} made"
                    } else {
                        " — no trades"
                    },
            )
            if (last.note.isNotBlank()) {
                VSpace(4)
                Text(last.note, style = MaterialTheme.typography.bodyMedium, color = Palette.Text)
            }
        }
    }
}

@Composable
private fun Stat(label: String, value: String, color: Color) {
    Column {
        Text(value, style = Figures.merge(MaterialTheme.typography.titleSmall), color = color)
        Text(label, style = MaterialTheme.typography.labelMedium, color = Palette.Faint)
    }
}

/** The only way money enters: two fixed taps, disabled while anything is in flight. */
@Composable
private fun DepositRow(state: PaperState, onDeposit: (Int) -> Unit) {
    val busy = state.depositInFlight || state.acting
    Row(
        Modifier.padding(top = 14.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Button(onClick = { onDeposit(50) }, enabled = !busy) { Text("+ \$50") }
        OutlinedButton(onClick = { onDeposit(100) }, enabled = !busy) { Text("+ \$100") }
        if (state.depositInFlight) {
            CircularProgressIndicator(color = Palette.Brass, modifier = Modifier.size(20.dp))
        }
    }
}

/** Hermes's corner: its schedule, and the button that asks for a session now. */
@Composable
private fun HermesPanel(state: PaperState, snap: PaperSnapshot, onActNow: () -> Unit) {
    VSpace(20)
    Panel {
        Text("Hermes", style = MaterialTheme.typography.titleMedium)
        VSpace(6)
        Muted("Hermes watches the market while it's open and trades when it sees a move.")
        snap.nextSessionAt?.let {
            VSpace(4)
            Muted("Next session ${Format.localTime(it)}.")
        }
        if (snap.watchlist.isNotEmpty()) {
            VSpace(4)
            Muted("Watching ${joinNames(snap.watchlist)}.")
        }
        VSpace(12)
        if (state.acting) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(color = Palette.Brass, modifier = Modifier.size(20.dp))
                Spacer(Modifier.width(12.dp))
                Muted("Hermes is thinking…")
            }
        } else {
            Button(onClick = onActNow, enabled = !state.depositInFlight) {
                Text("Ask Hermes to trade now")
            }
        }
        state.lastAct?.let { act ->
            VSpace(14)
            HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
            VSpace(10)
            Muted("The session you asked for, ${Format.localTime(act.session.at)}.")
            if (act.session.note.isNotBlank()) {
                VSpace(4)
                Text(act.session.note, style = MaterialTheme.typography.bodyMedium, color = Palette.Text)
            }
            act.session.executed.forEach { trade ->
                VSpace(6)
                TradeRow(trade, divider = false)
            }
        }
    }
}

/**
 * The v3 race in one card: Hermes's judgment against the same system with
 * no Hermes in it, and both against simply holding SPY — three lines that
 * started from the same value on the same day. Under them, the lab books
 * (Playbook v7): every variant the server reports, the crypto book
 * included, each a tap away from its own positions and trades.
 */
@Composable
private fun ScorecardPanel(card: PaperScorecard, onOpenLab: (String) -> Unit) {
    VSpace(20)
    Panel {
        Text("Scorecard", style = MaterialTheme.typography.titleMedium)
        VSpace(6)
        Muted("Day ${card.tradingDays} of ${card.windowDays} — three lines, one starting line.")
        VSpace(10)
        ScorecardRow("Hermes", card.real)
        ScorecardRow("Signals only", card.shadow)
        ScorecardRow("SPY buy & hold", card.spyHold)
        if (card.variants.isNotEmpty()) {
            VSpace(12)
            HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
            VSpace(10)
            Muted("Lab books — tap one to see its positions and trades.")
            VSpace(4)
            card.variants.forEach { variant -> LabRow(variant, onOpenLab) }
        }
    }
}

/** One lab book's scorecard line: its value, its return on its own base, its trade count. */
@Composable
private fun LabRow(variant: PaperScorecardVariant, onOpenLab: (String) -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .clickable { onOpenLab(variant.name) }
            .padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(
                labBookTitle(variant.name),
                style = MaterialTheme.typography.bodyMedium,
                color = Palette.Text,
            )
            Muted("${variant.trades} trade${if (variant.trades == 1) "" else "s"}")
        }
        Text(
            Format.moneyExact(variant.value),
            style = Figures.merge(MaterialTheme.typography.bodyMedium),
            color = Palette.Text,
        )
        Spacer(Modifier.width(10.dp))
        Text(
            Format.signedPct(variant.returnPct),
            style = Figures.merge(MaterialTheme.typography.bodyMedium),
            color = if (variant.returnPct >= 0) Palette.Sage else Palette.Coral,
        )
    }
}

@Composable
private fun ScorecardRow(label: String, line: PaperScorecardLine) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, color = Palette.Text)
        Text(
            Format.moneyExact(line.value),
            style = Figures.merge(MaterialTheme.typography.bodyMedium),
            color = Palette.Text,
        )
        Spacer(Modifier.width(10.dp))
        Text(
            Format.signedPct(line.returnPct),
            style = Figures.merge(MaterialTheme.typography.bodyMedium),
            color = if (line.returnPct >= 0) Palette.Sage else Palette.Coral,
        )
    }
}

@Composable
private fun PositionRow(p: PaperPosition) {
    Column(Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(p.ticker, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
            Text(
                Format.moneyExact(p.value),
                style = Figures.merge(MaterialTheme.typography.titleSmall),
                color = Palette.Text,
            )
        }
        VSpace(3)
        Row(verticalAlignment = Alignment.CenterVertically) {
            Muted(
                "${Format.shares(p.shares)} shares · avg ${Format.moneyExact(p.avgCost)} → ${Format.moneyExact(p.price)}",
                Modifier.weight(1f),
            )
            Text(
                "${Format.signedMoney(p.pnl)} (${Format.signedPct(p.pnlPct)})",
                style = Figures.merge(MaterialTheme.typography.bodySmall),
                color = if (p.pnl >= 0) Palette.Sage else Palette.Coral,
            )
        }
    }
    HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
}

@Composable
private fun TradeRow(t: PaperTrade, divider: Boolean = true) {
    Column(Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            TradeChip(t.action)
            Spacer(Modifier.width(10.dp))
            Text(t.ticker, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
            Text(
                Format.moneyExact(t.amount),
                style = Figures.merge(MaterialTheme.typography.bodyMedium),
                color = Palette.Text,
            )
        }
        VSpace(4)
        Muted("${Format.shares(t.shares)} @ ${Format.moneyExact(t.price)} · ${Format.localTime(t.at)}")
        if (t.reason.isNotBlank()) {
            VSpace(2)
            Text(t.reason, style = MaterialTheme.typography.bodySmall, color = Palette.Muted)
        }
    }
    if (divider) HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
}

/** BUY in sage, SELL in coral, anything else in brass. */
@Composable
private fun TradeChip(action: String) {
    val color = when {
        action.equals("BUY", ignoreCase = true) -> Palette.Sage
        action.equals("SELL", ignoreCase = true) -> Palette.Coral
        else -> Palette.Brass
    }
    Box(
        Modifier
            .clip(RoundedCornerShape(6.dp))
            .background(color.copy(alpha = 0.16f))
            .padding(horizontal = 8.dp, vertical = 3.dp),
    ) {
        Text(action.uppercase(), style = MaterialTheme.typography.labelMedium, color = color)
    }
}

/**
 * One lab book opened up (Playbook v7): what it's worth against its own
 * base, the positions it holds with the stop each is judged against, and
 * its own trade log with the system's reasons — the crypto book's Bitcoin
 * included. Refetched every time the view opens.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LabBookContent(
    state: LabBookState,
    onRefresh: () -> Unit,
    modifier: Modifier = Modifier,
) {
    PullToRefreshBox(isRefreshing = state.loading, onRefresh = onRefresh, modifier = modifier.fillMaxSize()) {
        val book = state.book
        if (book == null) {
            LabEmpty(state, onRefresh)
            return@PullToRefreshBox
        }
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 4.dp, 16.dp, 32.dp)) {
            item { LabPanel(book) }
            state.error?.let {
                item {
                    VSpace(10)
                    ErrorNote(it)
                }
            }
            item { SectionTitle("Positions") }
            if (book.positions.isEmpty()) {
                item { Muted("No positions right now.") }
            } else {
                items(book.positions, key = { it.ticker }) { LabPositionRow(it) }
            }
            item { SectionTitle("Trades") }
            if (book.trades.isEmpty()) {
                item { Muted("This book hasn't traded yet.") }
            } else {
                items(book.trades, key = { it.id.ifBlank { it.at + it.ticker + it.action } }) { TradeRow(it) }
            }
        }
    }
}

@Composable
private fun LabEmpty(state: LabBookState, onRefresh: () -> Unit) {
    val error = state.error
    val title = state.name?.let { labBookTitle(it) } ?: "Lab book"
    Column(
        Modifier.fillMaxSize().padding(24.dp),
        verticalArrangement = Arrangement.Center,
    ) {
        when {
            state.loading || error == null -> {
                CircularProgressIndicator(color = Palette.Brass, modifier = Modifier.size(28.dp))
                VSpace(16)
                Muted("Asking Nexus about the $title book.")
            }
            else -> {
                Text("Nexus didn't answer", style = MaterialTheme.typography.headlineSmall)
                VSpace(10)
                ErrorNote(error)
                VSpace(20)
                Button(onClick = onRefresh) { Text("Try again") }
            }
        }
    }
}

/** The book in one block: its value, and the base that value is judged against. */
@Composable
private fun LabPanel(book: PaperLabBook) {
    Panel(Modifier.padding(top = 8.dp)) {
        Muted("${labBookTitle(book.name)} — lab book, fake money")
        VSpace(6)
        Text(
            Format.moneyExact(book.value),
            style = Figures.merge(MaterialTheme.typography.headlineMedium),
            color = Palette.Brass,
        )
        VSpace(14)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Stat("Cash", Format.moneyExact(book.cash), Palette.Text)
            Stat("Started from", Format.moneyExact(book.base), Palette.Text)
            Stat(
                "Return",
                Format.signedPct(book.returnPct),
                if (book.returnPct >= 0) Palette.Sage else Palette.Coral,
            )
        }
        if (book.day.buysToday > 0) {
            VSpace(10)
            Muted("${book.day.buysToday} buy${if (book.day.buysToday == 1) "" else "s"} today.")
        }
    }
}

@Composable
private fun LabPositionRow(p: PaperLabPosition) {
    Column(Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(p.ticker, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
            Text(
                Format.moneyExact(p.value),
                style = Figures.merge(MaterialTheme.typography.titleSmall),
                color = Palette.Text,
            )
        }
        VSpace(3)
        Row(verticalAlignment = Alignment.CenterVertically) {
            Muted(
                "${Format.shares(p.shares)} shares · avg ${Format.moneyExact(p.avgCost)} → ${Format.moneyExact(p.price)}",
                Modifier.weight(1f),
            )
            Text(
                "${Format.signedMoney(p.pnl)} (${Format.signedPct(p.pnlPct)})",
                style = Figures.merge(MaterialTheme.typography.bodySmall),
                color = if (p.pnl >= 0) Palette.Sage else Palette.Coral,
            )
        }
        p.stopPrice?.let {
            VSpace(2)
            Muted("Stop at ${Format.moneyExact(it)}")
        }
    }
    HorizontalDivider(color = Palette.Rule.copy(alpha = 0.5f))
}
