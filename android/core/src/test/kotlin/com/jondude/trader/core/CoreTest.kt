package com.jondude.trader.core

import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneId

fun fixtureText(): String =
    requireNotNull(object {}.javaClass.getResource("/bundle.json")) { "fixture missing" }.readText()

class BundleTest {
    private val bundle = parseBundle(fixtureText())

    @Test fun `parses the sample results file Python writes`() {
        assertEquals(SUPPORTED_SCHEMA, bundle.schema)
        assertEquals(3, bundle.runs.size)
        assertTrue(bundle.selfcheck!!.ok)
        assertEquals("2020-01-01", bundle.splits.testStart)
        val spy = bundle.runs.first()
        assertEquals("200-day trend on SPY", spy.title)
        assertEquals(listOf("SPY"), spy.tickers)
        assertEquals(spy.curve.dates.size, spy.curve.strategy.size)
        assertEquals(spy.curve.dates.size, spy.curve.buyAndHold.size)
        assertTrue(spy.columns.strategy.end < bundle.splits.testStart)
        assertTrue(spy.verdict.first().startsWith("At double costs"))
        assertEquals(1, bundle.log.runs)
    }

    @Test fun `walk-forward windows come through`() {
        val wf = bundle.runs.first { it.isWalkForward }
        assertTrue(wf.windows.isNotEmpty())
        assertTrue(wf.windows.first().chosen.containsKey("lookback"))
    }

    @Test fun `unknown fields are ignored and missing numbers are null`() {
        val text = """{"schema":1,"generated_at":"x","splits":{"validation_start":"a","test_start":"b"},
            "brand_new_field":{"a":1},"runs":[]}"""
        val b = parseBundle(text)
        assertTrue(b.runs.isEmpty())
        assertNull(b.selfcheck)
    }

    @Test fun `a newer schema asks for an app update`() {
        val text = """{"schema":99,"generated_at":"x","splits":{"validation_start":"a","test_start":"b"}}"""
        val e = assertThrows(TraderException::class.java) { parseBundle(text) }
        assertTrue(e.message!!.contains("newer version of the app"))
    }

    @Test fun `a broken file gives a readable error`() {
        val e = assertThrows(TraderException::class.java) { parseBundle("<html>") }
        assertTrue(e.message!!.startsWith("The results file couldn't be read"))
    }
}

class FormatTest {
    @Test fun numbers() {
        assertEquals("7.2%", Format.pct(0.0721))
        assertEquals("-28.0%", Format.pct(-0.28))
        assertEquals("+1.5%", Format.signedPct(0.015))
        assertEquals("0.65", Format.num(0.6512))
        assertEquals("15,073", Format.int(15073.4))
        assertEquals("$100,000", Format.money(100000.0))
        assertEquals("–", Format.pct(null))
        assertEquals("–", Format.num(Double.NaN))
        assertEquals("$1.2M", Format.compactMoney(1_234_567.0))
        assertEquals("$85k", Format.compactMoney(85_300.0))
    }

    @Test fun dates() {
        assertEquals("Dec 2019", Format.monthYear("2019-12-31"))
        assertEquals("Feb 1993 – Dec 2019", Format.period("1993-02-01", "2019-12-31"))
        assertEquals("Dec 31, 2019", Format.day("2019-12-31"))
        assertEquals("nonsense", Format.day("nonsense"))
        assertEquals(
            "Dec 13, 5:42 PM",
            Format.localTime("2026-12-13T22:42:00+00:00", ZoneId.of("America/New_York")),
        )
        assertEquals("lookback 200, band 0", Format.settings(mapOf("lookback" to 200, "band" to 0.0)))
    }

    @Test fun `scorecard rows know which way is better`() {
        val a = Metrics(cagr = 0.05, volatility = 0.10, maxDrawdown = -0.2)
        val b = Metrics(cagr = 0.07, volatility = 0.18, maxDrawdown = -0.5)
        assertEquals(false, Scorecard.row("cagr").beats(a, b))
        assertEquals(true, Scorecard.row("volatility").beats(a, b))
        assertEquals(true, Scorecard.row("max_drawdown").beats(a, b))
        assertNull(Scorecard.row("orders").beats(a, b))
        assertNull(Scorecard.row("sharpe").beats(a, b))
        assertEquals("-20.0%", Scorecard.row("max_drawdown").format(a))
    }

    @Test fun `wins at double costs match the Python verdict`() {
        val run = parseBundle(fixtureText()).runs.first()
        val wins = Scorecard.winsAtDoubleCosts(run).map { it.label.lowercase() }
        for (w in wins) assertTrue("$w missing from ${run.verdict.first()}", run.verdict.first().contains(w))
    }
}

class SeriesTest {
    @Test fun drawdown() {
        val dd = Series.drawdown(listOf(100.0, 120.0, 90.0, 130.0))
        assertEquals(listOf(0.0, 0.0, -0.25, 0.0), dd)
        assertEquals(-0.1, Series.drawdown(listOf(90.0), initial = 100.0).single(), 1e-12)
    }

    @Test fun rebaseAndRange() {
        assertEquals(listOf(1.0, 1.5), Series.rebase(listOf(10.0, 15.0)))
        assertEquals(1.0 to 9.0, Series.range(listOf(3.0, 9.0), listOf(1.0, Double.NaN)))
        assertEquals(4.0 to 6.0, Series.range(listOf(5.0)))
        assertEquals(0.0 to 1.0, Series.range(emptyList()))
    }

    @Test fun logTicks() {
        assertEquals(listOf(100_000.0, 200_000.0, 500_000.0), Series.logTicks(90_000.0, 600_000.0))
        assertEquals(listOf(1e3, 1e4, 1e5, 1e6), Series.logTicks(500.0, 2e6, 4))
        assertEquals(listOf(3.0), Series.logTicks(3.0, 3.0))
    }

    @Test fun niceTicks() {
        assertEquals(listOf(0.0, 50.0, 100.0), Series.niceTicks(0.0, 100.0, 2))
        assertEquals(listOf(-0.4, -0.2, 0.0), Series.niceTicks(-0.45, 0.0, 4).map { Math.round(it * 10) / 10.0 })
        assertEquals(listOf(5.0), Series.niceTicks(5.0, 5.0))
    }

    @Test fun indexAndYears() {
        assertEquals(0, Series.indexAt(-1f, 10))
        assertEquals(9, Series.indexAt(2f, 10))
        assertEquals(5, Series.indexAt(0.5f, 11))
        val marks = Series.yearMarks(listOf("2018-12-31", "2019-01-02", "2019-06-01", "2020-01-02"))
        assertEquals(listOf(1 to "2019", 3 to "2020"), marks)
        assertTrue(Series.yearMarks((1990..2020).map { "$it-01-02" }, maxMarks = 5).size <= 6)
    }
}

class RunFormTest {
    @Test fun `a plain backtest`() {
        val r = RunForm(tickers = "spy, tlt gld", settings = mapOf("lookback" to "150", "band" to ""), note = " why ")
            .toRequest() as RunForm.Result.Ok
        assertEquals(listOf("SPY", "TLT", "GLD"), r.request.tickers)
        assertEquals(mapOf("lookback" to JsonPrimitive(150L)), r.request.params)
        assertEquals("why", r.request.note)
        assertTrue(r.request.grid.isEmpty())
    }

    @Test fun `a walk-forward grid`() {
        val r = RunForm(kind = "walkforward", settings = mapOf("lookback" to "100, 150,200 200", "band" to "0,0.01"))
            .toRequest() as RunForm.Result.Ok
        assertEquals(listOf(100L, 150L, 200L).map { JsonPrimitive(it) }, r.request.grid["lookback"])
        assertEquals(listOf(JsonPrimitive(0L), JsonPrimitive(0.01)), r.request.grid["band"])
        assertTrue(r.request.params.isEmpty())
    }

    @Test fun `problems are listed in plain words`() {
        val r = RunForm(
            tickers = "SPY \$\$\$",
            settings = mapOf("lookback" to "long"),
            capital = "-5",
            split = "test",
        ).toRequest() as RunForm.Result.Invalid
        assertTrue(r.problems.any { it.contains("\"$$$\" isn't a ticker") })
        assertTrue(r.problems.any { it.startsWith("lookback must be a number") })
        assertTrue(r.problems.any { it.startsWith("Starting amount") })
        assertTrue(r.problems.any { it.contains("research, training or validation") })
        val empty = RunForm(tickers = " ").toRequest() as RunForm.Result.Invalid
        assertTrue(empty.problems.contains("Add at least one ticker."))
        val big = RunForm(kind = "walkforward", settings = mapOf("lookback" to (2..60).joinToString(",")))
            .toRequest() as RunForm.Result.Invalid
        assertTrue(big.problems.single().contains("combinations"))
        val many = RunForm(tickers = (1..11).joinToString(" ") { "T$it" }).toRequest() as RunForm.Result.Invalid
        assertTrue(many.problems.single().contains("at most 10"))
    }

    @Test fun `the locked test period is never offered`() {
        assertFalse("test" in RunForm.PERIODS)
        assertFalse("all" in RunForm.PERIODS)
    }
}

class UpdateCheckerTest {
    private fun release(tag: String, apk: Boolean = true, pre: Boolean = false) = """
        {"tag_name":"$tag","prerelease":$pre,"body":"notes",
         "assets":[${if (apk) """{"name":"Trader-1-$tag.apk","size":123,"browser_download_url":"https://x/a.apk"}""" else ""}]}
    """

    @Test fun `version code is the trailing number`() {
        assertEquals(42, UpdateChecker.versionCodeOf("v1.0.42"))
        assertNull(UpdateChecker.versionCodeOf("latest"))
    }

    @Test fun `offers only newer builds that have an apk`() {
        val checker = UpdateChecker(FakeHttp())
        assertEquals(12, checker.parse(release("v1.0.12"), 11)?.versionCode)
        assertEquals("https://x/a.apk", checker.parse(release("v1.0.12"), 11)?.apkUrl)
        assertNull(checker.parse(release("v1.0.12"), 12))
        assertNull(checker.parse(release("v1.0.13", apk = false), 12))
        assertNull(checker.parse(release("v1.0.13", pre = true), 12))
    }

    @Test fun `no release yet is not an error`() {
        assertNull(UpdateChecker(FakeHttp(HttpResponse(404, ""))).check(1))
        val e = assertThrows(TraderException::class.java) { UpdateChecker(FakeHttp(HttpResponse(500, ""))).check(1) }
        assertTrue(e.message!!.contains("500"))
    }
}

class ResultsClientTest {
    @Test fun `fetches and validates`() {
        val http = FakeHttp(HttpResponse(200, fixtureText()))
        val text = ResultsClient(http).fetchText()
        assertEquals(3, parseBundle(text).runs.size)
        assertTrue(http.lastUrl!!.startsWith(Feed.LATEST_URL + "?t="))
    }

    @Test fun `explains a missing file and a broken one`() {
        val missing = assertThrows(TraderException::class.java) { ResultsClient(FakeHttp(HttpResponse(404, ""))).fetchText() }
        assertTrue(missing.message!!.contains("No results are published yet"))
        val broken = assertThrows(TraderException::class.java) { ResultsClient(FakeHttp(HttpResponse(200, "{}"))).fetchText() }
        assertTrue(broken.message!!.contains("couldn't be read"))
        val offline = assertThrows(TraderException::class.java) { ResultsClient(FakeHttp(error = java.io.IOException("x"))).fetchText() }
        assertTrue(offline.message!!.contains("Couldn't reach GitHub"))
    }
}

class FakeHttp(
    private val response: HttpResponse = HttpResponse(200, "{}"),
    private val error: java.io.IOException? = null,
) : HttpTransport {
    var lastUrl: String? = null

    override fun get(url: String, headers: Map<String, String>, readTimeoutMs: Int): HttpResponse {
        lastUrl = url
        error?.let { throw it }
        return response
    }

    override fun post(url: String, json: String, headers: Map<String, String>, readTimeoutMs: Int): HttpResponse =
        get(url, headers, readTimeoutMs)
}
