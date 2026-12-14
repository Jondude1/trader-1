package com.jondude.trader

import com.jondude.trader.core.ParamInfo
import com.jondude.trader.core.RunForm
import com.jondude.trader.core.StrategyInfo
import com.jondude.trader.core.parseBundle
import com.jondude.trader.store.MyRunsStore
import com.jondude.trader.store.NexusSettings
import com.jondude.trader.ui.MainViewModel
import com.jondude.trader.ui.components.headlineSummary
import com.jondude.trader.ui.components.joinNames
import com.jondude.trader.ui.components.runDescription
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class LogicTest {
    @get:Rule val tmp = TemporaryFolder()

    private val bundle = parseBundle(requireNotNull(javaClass.getResource("/bundle.json")).readText())

    @Test fun myRunsKeepNewestFirstAndSurviveARestart() = runTest {
        val file = tmp.newFile("my-runs.json").also { it.delete() }
        val store = MyRunsStore(file, limit = 2)
        val (a, b, c) = bundle.runs
        store.add(a)
        store.add(b)
        store.add(c)
        assertEquals(listOf(c.id, b.id), store.runs.value.map { it.id })
        store.add(b) // adding again moves it to the top without a duplicate
        assertEquals(listOf(b.id, c.id), store.runs.value.map { it.id })

        val reopened = MyRunsStore(file, limit = 2)
        reopened.load()
        assertEquals(listOf(b.id, c.id), reopened.runs.value.map { it.id })
        reopened.remove(b.id)
        assertEquals(listOf(c.id), reopened.runs.value.map { it.id })
    }

    @Test fun aBrokenRunsFileStartsEmpty() = runTest {
        val file = tmp.newFile("bad.json").apply { writeText("{not json") }
        val store = MyRunsStore(file)
        store.load()
        assertTrue(store.runs.value.isEmpty())
    }

    @Test fun nexusIsAutomaticByDefault() {
        val plain = NexusSettings()
        assertTrue(plain.configured) // automatic discovery counts as configured
        assertFalse(plain.hasOverride)

        val found = NexusSettings(autoBaseUrl = "http://100.65.202.81:8772")
        assertTrue(found.configured)
        assertFalse(found.hasOverride)

        val manual = NexusSettings(address = "nexus", token = "t")
        assertTrue(manual.configured)
        assertTrue(manual.hasOverride)
    }

    @Test fun gridSuggestionsAroundTheDefault() {
        assertEquals("100, 150, 200, 250", MainViewModel.suggestGrid("200"))
        assertEquals("1, 2, 3", MainViewModel.suggestGrid("2"))
        assertEquals("0.5", MainViewModel.suggestGrid("0.5"))
        assertEquals("0", MainViewModel.suggestGrid("0"))
    }

    @Test fun pickingAStrategyFillsItsDefaults() {
        val info = StrategyInfo("sma_trend", "", listOf(ParamInfo("lookback", JsonPrimitive(200)), ParamInfo("band", JsonPrimitive(0.0))))
        val plain = MainViewModel.withStrategy(RunForm(settings = emptyMap()), info)
        assertEquals(mapOf("lookback" to "200", "band" to "0.0"), plain.settings)
        val walk = MainViewModel.withStrategy(RunForm(kind = "walkforward", settings = emptyMap()), info)
        assertEquals("100, 150, 200, 250", walk.settings["lookback"])
        assertTrue(walk.toRequest() is RunForm.Result.Ok)
    }

    @Test fun plainWords() {
        assertEquals("SPY, TLT and GLD", joinNames(listOf("SPY", "TLT", "GLD")))
        assertEquals("Backtest of sma_trend (lookback 200, band 0) on SPY", runDescription(bundle.runs.first()))
        assertTrue(headlineSummary(bundle.runs.first()).contains("of 3") || headlineSummary(bundle.runs.first()).contains("all 3"))
    }
}
