package com.jondude.trader

import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.github.takahirom.roborazzi.captureRoboImage
import com.jondude.trader.core.Health
import com.jondude.trader.core.LogSummary
import com.jondude.trader.core.PaperLastSession
import com.jondude.trader.core.PaperLabBook
import com.jondude.trader.core.PaperLabDay
import com.jondude.trader.core.PaperLabPosition
import com.jondude.trader.core.PaperPosition
import com.jondude.trader.core.PaperScorecard
import com.jondude.trader.core.PaperScorecardLine
import com.jondude.trader.core.PaperScorecardVariant
import com.jondude.trader.core.PaperSnapshot
import com.jondude.trader.core.PaperTrade
import com.jondude.trader.core.ParamInfo
import com.jondude.trader.core.ResultsBundle
import com.jondude.trader.core.RunForm
import com.jondude.trader.core.StrategyInfo
import com.jondude.trader.core.UpdateInfo
import com.jondude.trader.core.parseBundle
import com.jondude.trader.store.NexusSettings
import com.jondude.trader.store.ResultsState
import com.jondude.trader.ui.ConnectionTest
import com.jondude.trader.ui.LabBookState
import com.jondude.trader.ui.LiveLogState
import com.jondude.trader.ui.NewRunState
import com.jondude.trader.ui.PaperState
import com.jondude.trader.ui.screens.LabBookContent
import com.jondude.trader.ui.screens.LogContent
import com.jondude.trader.ui.screens.NewRunContent
import com.jondude.trader.ui.screens.PaperContent
import com.jondude.trader.ui.screens.ResultsContent
import com.jondude.trader.ui.screens.RunDetailContent
import com.jondude.trader.ui.screens.SettingsContent
import com.jondude.trader.ui.theme.Palette
import com.jondude.trader.ui.theme.TraderTheme
import com.jondude.trader.update.UpdateState
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Draws every screen from the sample results file, checks the key text is
 * there, and saves a picture of each (uploaded by CI for review).
 */
@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "w411dp-h891dp-xxhdpi")
class ScreensTest {
    @get:Rule val compose = createComposeRule()

    private val bundle: ResultsBundle =
        parseBundle(requireNotNull(javaClass.getResource("/bundle.json")).readText())

    private fun show(content: @Composable () -> Unit) {
        compose.setContent { TraderTheme { Surface(color = Palette.Ink) { content() } } }
    }

    private val paperSnapshot = PaperSnapshot(
        cash = 32.50,
        depositsTotal = 150.0,
        positions = listOf(
            PaperPosition(
                ticker = "SPY",
                shares = 0.6446,
                avgCost = 182.34,
                price = 190.10,
                value = 122.54,
                pnl = 5.04,
                pnlPct = 0.0429,
            ),
        ),
        positionsValue = 122.54,
        totalValue = 155.04,
        totalPnl = 5.04,
        updatedAt = "2026-12-14T13:45:00Z",
        nextSessionAt = "2026-12-14T15:30:00Z",
        lastSession = PaperLastSession("2026-12-14T13:30:00Z", "Bought a first slice of SPY.", 1),
        watchlist = listOf("SPY", "QQQ", "TLT"),
    )

    private val paperTrades = listOf(
        PaperTrade("t1", "2026-12-14T13:30:05Z", "BUY", "SPY", 0.6446, 182.34, 117.50, "Trend is up and cash was idle."),
    )

    @Test
    @Config(qualifiers = "w411dp-h1800dp-xxhdpi")
    fun paper() {
        show {
            PaperContent(
                PaperState(snapshot = paperSnapshot, trades = paperTrades, loaded = true),
                onRefresh = {},
                onDeposit = {},
                onActNow = {},
            )
        }
        compose.onNodeWithText("Paper account — fake money").assertExists()
        compose.onNodeWithText("$155.04").assertExists()
        compose.onNodeWithText("+ $50").assertExists()
        compose.onNodeWithText("Ask Hermes to trade now").assertExists()
        compose.onNodeWithText("0.6446 shares · avg $182.34 → $190.10").assertExists()
        compose.onNodeWithText("Trend is up and cash was idle.").assertExists()
        compose.onRoot().captureRoboImage("screenshots/09-paper.png")
    }

    @Test fun paperDepositTaps() {
        var deposited: Int? = null
        show {
            PaperContent(
                PaperState(snapshot = paperSnapshot, trades = paperTrades, loaded = true),
                onRefresh = {},
                onDeposit = { deposited = it },
                onActNow = {},
            )
        }
        compose.onNodeWithText("+ $100").performClick()
        assertEquals(100, deposited)
    }

    @Test
    @Config(qualifiers = "w411dp-h1800dp-xxhdpi")
    fun paperScorecard() {
        val card = PaperScorecard(
            raceStartDate = "2026-12-14",
            tradingDays = 3,
            windowDays = 60,
            real = PaperScorecardLine(155.04, 0.0336),
            shadow = PaperScorecardLine(150.10, 0.0007),
            spyHold = PaperScorecardLine(148.00, -0.0133),
        )
        show {
            PaperContent(
                PaperState(snapshot = paperSnapshot, trades = paperTrades, scorecard = card, loaded = true),
                onRefresh = {},
                onDeposit = {},
                onActNow = {},
            )
        }
        compose.onNodeWithText("Scorecard").assertExists()
        compose.onNodeWithText("Day 3 of 60 — three lines, one starting line.").assertExists()
        // "Hermes" also titles the Hermes panel above, so it matches twice.
        compose.onAllNodesWithText("Hermes").assertCountEquals(2)
        compose.onNodeWithText("Signals only").assertExists()
        compose.onNodeWithText("SPY buy & hold").assertExists()
        compose.onNodeWithText("$150.10").assertExists()
        compose.onNodeWithText("$148.00").assertExists()
        compose.onRoot().captureRoboImage("screenshots/11-paper-scorecard.png")
    }

    @Test
    @Config(qualifiers = "w411dp-h1800dp-xxhdpi")
    fun paperScorecardLabBooks() {
        val card = PaperScorecard(
            raceStartDate = "2026-12-14",
            tradingDays = 3,
            windowDays = 60,
            real = PaperScorecardLine(155.04, 0.0336),
            shadow = PaperScorecardLine(150.10, 0.0007),
            spyHold = PaperScorecardLine(148.00, -0.0133),
            variants = listOf(
                PaperScorecardVariant(name = "champion", value = 150.10, returnPct = 0.0007, trades = 4),
                PaperScorecardVariant(name = "crypto", value = 80.50, returnPct = 0.0733, trades = 1),
            ),
        )
        var opened: String? = null
        show {
            PaperContent(
                PaperState(snapshot = paperSnapshot, trades = paperTrades, scorecard = card, loaded = true),
                onRefresh = {},
                onDeposit = {},
                onActNow = {},
                onOpenLab = { opened = it },
            )
        }
        compose.onNodeWithText("Lab books — tap one to see its positions and trades.").assertExists()
        compose.onNodeWithText("Champion").assertExists()
        compose.onNodeWithText("4 trades").assertExists()
        compose.onNodeWithText("Crypto").assertExists()
        compose.onNodeWithText("$80.50").assertExists()
        compose.onNodeWithText("1 trade").assertExists()
        compose.onNodeWithText("Crypto").performClick()
        assertEquals("crypto", opened)
    }

    @Test
    @Config(qualifiers = "w411dp-h1800dp-xxhdpi")
    fun labBookDetail() {
        val book = PaperLabBook(
            name = "crypto",
            cash = 20.0,
            value = 80.50,
            base = 75.0,
            returnPct = 0.0733,
            positions = listOf(
                PaperLabPosition(
                    ticker = "BTC-USD",
                    shares = 0.55,
                    avgCost = 100.0,
                    price = 110.0,
                    pnlPct = 0.1,
                    stopPrice = 95.0,
                ),
            ),
            trades = listOf(
                PaperTrade(
                    "c1",
                    "2026-12-14T15:05:00Z",
                    "BUY",
                    "BTC-USD",
                    0.55,
                    100.50,
                    55.28,
                    "Bought by the system's crypto rules.",
                ),
            ),
            day = PaperLabDay(buysToday = 1),
        )
        show { LabBookContent(LabBookState(name = "crypto", book = book), onRefresh = {}) }
        compose.onNodeWithText("Crypto — lab book, fake money").assertExists()
        compose.onNodeWithText("$80.50").assertExists()
        compose.onNodeWithText("$75.00").assertExists()
        compose.onNodeWithText("+7.3%").assertExists()
        compose.onNodeWithText("1 buy today.").assertExists()
        // The position row and the trade row both name the coin.
        compose.onAllNodesWithText("BTC-USD").assertCountEquals(2)
        compose.onNodeWithText("Stop at $95.00").assertExists()
        compose.onNodeWithText("Bought by the system's crypto rules.").assertExists()
        compose.onRoot().captureRoboImage("screenshots/12-paper-lab-crypto.png")
    }

    @Test fun paperEmpty() {
        show {
            PaperContent(
                PaperState(snapshot = PaperSnapshot(updatedAt = "2026-12-14T13:45:00Z"), loaded = true),
                onRefresh = {},
                onDeposit = {},
                onActNow = {},
            )
        }
        compose.onNodeWithText("No positions yet.").assertExists()
        compose.onNodeWithText("Add $50 to give Hermes something to work with.").assertExists()
        compose.onRoot().captureRoboImage("screenshots/10-paper-empty.png")
    }

    @Test fun results() {
        show { ResultsContent(ResultsState(bundle = bundle), emptyList(), onOpen = {}, onRefresh = {}) }
        compose.onNodeWithText("Engine checks passed").assertExists()
        compose.onNodeWithText(bundle.runs.first().title).assertExists()
        compose.onRoot().captureRoboImage("screenshots/01-results.png")
    }

    @Test fun resultsOpensARun() {
        var opened: String? = null
        show { ResultsContent(ResultsState(bundle = bundle), emptyList(), onOpen = { opened = it }, onRefresh = {}) }
        compose.onNodeWithText("See the full scorecard").performClick()
        assertEquals(bundle.runs.first().id, opened)
    }

    @Test fun resultsWithNothingYet() {
        show { ResultsContent(ResultsState(error = "No results are published yet."), emptyList(), {}, {}) }
        compose.onNodeWithText("No results on this phone yet").assertExists()
        compose.onNodeWithText("Try again").assertExists()
        compose.onRoot().captureRoboImage("screenshots/02-results-empty.png")
    }

    @Test
    @Config(qualifiers = "w411dp-h2600dp-xxhdpi")
    fun runDetail() {
        show { RunDetailContent(bundle.runs.first(), mine = false, onForget = {}) }
        compose.onNodeWithText("Scorecard").assertExists()
        compose.onNodeWithText("Ending value").assertExists()
        compose.onRoot().captureRoboImage("screenshots/03-run-detail.png")
    }

    @Test
    @Config(qualifiers = "w411dp-h2600dp-xxhdpi")
    fun walkForwardDetail() {
        val walk = bundle.runs.first { it.isWalkForward }
        show { RunDetailContent(walk, mine = true, onForget = {}, initialLogScale = false) }
        compose.onNodeWithText("Walk-forward windows").assertExists()
        compose.onNodeWithText("Remove from this phone").assertExists()
        compose.onRoot().captureRoboImage("screenshots/04-walk-forward.png")
    }

    private val strategies = listOf(
        StrategyInfo(
            "sma_trend",
            "Hold each ticker while its close is above its moving average.",
            listOf(ParamInfo("lookback", JsonPrimitive(200)), ParamInfo("band", JsonPrimitive(0.0))),
        ),
        StrategyInfo("buy_and_hold_bonds", "", emptyList()),
    )

    @Test
    @Config(qualifiers = "w411dp-h2200dp-xxhdpi")
    fun newRun() {
        val state = NewRunState(
            form = RunForm(settings = mapOf("lookback" to "200", "band" to "0"), note = "Trend should cut the 2008 drop"),
            strategies = strategies,
            health = Health(ok = true, version = "0.1.0", source = "yahoo", splits = bundle.splits),
            problems = listOf("\"SP Y\" isn't a ticker symbol."),
        )
        var ran = false
        show {
            NewRunContent(state, true, bundle.splits, {}, {}, {}, {}, {}, onRun = { ran = true })
        }
        compose.onNodeWithText("Run backtest").assertExists()
        compose.onRoot().captureRoboImage("screenshots/05-new-run.png")
        compose.onNodeWithText("Run backtest").performClick()
        assertEquals(true, ran)
    }

    @Test fun newRunNeedsNexus() {
        show { NewRunContent(NewRunState(), false, bundle.splits, {}, {}, {}, {}, {}, {}) }
        compose.onNodeWithText("Set up Nexus").assertExists()
        compose.onRoot().captureRoboImage("screenshots/06-new-run-setup.png")
    }

    @Test fun log() {
        show {
            LogContent(
                published = bundle.log.takeIf { it.runs > 0 } ?: LogSummary(runs = 3, variants = 6),
                publishedAt = bundle.generatedAt,
                live = LiveLogState(),
                nexusConfigured = true,
                onRefreshLive = {},
            )
        }
        compose.onNodeWithText("variants tried").assertExists()
        compose.onRoot().captureRoboImage("screenshots/07-log.png")
    }

    @Test
    @Config(qualifiers = "w411dp-h1600dp-xxhdpi")
    fun settings() {
        val info = UpdateInfo(42, "v1.0.42", "https://example.invalid/a.apk", "Trader-1-v1.0.42.apk", 9_400_000, "")
        show {
            SettingsContent(
                nexus = NexusSettings(address = "nexus"),
                connection = ConnectionTest.Ok(Health(ok = true, version = "0.1.0", source = "yahoo")),
                update = UpdateState.Available(info),
                versionName = "1.0.41",
                onSaveNexus = { _, _ -> },
                onUseAutomatic = {},
                onTest = {},
                onCheckUpdates = {},
                onInstall = {},
            )
        }
        compose.onNodeWithText("Install v1.0.42 (9.0 MB)").assertExists()
        compose.onNodeWithText("The app finds the trader service on Nexus by itself — no address or token to type.").assertExists()
        compose.onNodeWithText("Connected to trader 0.1.0, prices from Yahoo.").assertExists()
        compose.onRoot().captureRoboImage("screenshots/08-settings.png")
    }
}
