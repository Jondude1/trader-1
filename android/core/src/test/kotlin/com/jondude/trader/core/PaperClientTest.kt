package com.jondude.trader.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** The paper account endpoints, against a fake that routes by path and records posts. */
class PaperClientTest {
    private class RoutingHttp(private val routes: Map<String, HttpResponse>) : HttpTransport {
        var lastPostUrl: String? = null
        var lastPostBody: String? = null
        var lastPostTimeoutMs: Int? = null

        override fun get(url: String, headers: Map<String, String>, readTimeoutMs: Int): HttpResponse =
            routes.entries.firstOrNull { url.contains(it.key) }?.value ?: HttpResponse(404, """{"error":"no route"}""")

        override fun post(url: String, json: String, headers: Map<String, String>, readTimeoutMs: Int): HttpResponse {
            lastPostUrl = url
            lastPostBody = json
            lastPostTimeoutMs = readTimeoutMs
            return get(url, headers, readTimeoutMs)
        }
    }

    private val snapshotJson = """
        {
          "cash": 32.50,
          "deposits_total": 150,
          "positions": [
            {"ticker": "SPY", "shares": 0.6446, "avg_cost": 182.34, "price": 190.10,
             "value": 122.54, "pnl": 5.04, "pnl_pct": 0.0429}
          ],
          "positions_value": 122.54,
          "total_value": 155.04,
          "total_pnl": 5.04,
          "updated_at": "2026-12-14T13:45:00Z",
          "next_session_at": "2026-12-14T15:30:00Z",
          "last_session": {"at": "2026-12-14T13:30:00Z", "note": "Bought a first slice of SPY.", "trades_made": 1},
          "watchlist": ["SPY", "QQQ", "TLT"]
        }
    """.trimIndent()

    private val emptySnapshotJson = """
        {
          "cash": 0, "deposits_total": 0, "positions": [], "positions_value": 0,
          "total_value": 0, "total_pnl": 0, "updated_at": "2026-12-14T13:45:00Z",
          "next_session_at": null, "last_session": null, "watchlist": []
        }
    """.trimIndent()

    private val tradesJson = """
        {"trades": [
          {"id": "t1", "at": "2026-12-14T13:30:05Z", "action": "BUY", "ticker": "SPY",
           "shares": 0.6446, "price": 182.34, "amount": 117.50, "reason": "Trend is up and cash was idle."}
        ]}
    """.trimIndent()

    private fun client(http: HttpTransport) = NexusClient("x", null, http)

    @Test fun `snapshot with a position and a last session`() {
        val http = RoutingHttp(mapOf("/api/v1/paper" to HttpResponse(200, snapshotJson)))
        val s = client(http).paper()
        assertEquals(32.50, s.cash, 1e-9)
        assertEquals(150.0, s.depositsTotal, 1e-9)
        assertEquals(155.04, s.totalValue, 1e-9)
        val p = s.positions.single()
        assertEquals("SPY", p.ticker)
        assertEquals(0.6446, p.shares, 1e-9)
        assertEquals(182.34, p.avgCost, 1e-9)
        assertEquals(0.0429, p.pnlPct, 1e-9)
        assertEquals("2026-12-14T15:30:00Z", s.nextSessionAt)
        assertEquals("Bought a first slice of SPY.", s.lastSession?.note)
        assertEquals(1, s.lastSession?.tradesMade)
        assertEquals(listOf("SPY", "QQQ", "TLT"), s.watchlist)
    }

    @Test fun `snapshot before any money or trades`() {
        val http = RoutingHttp(mapOf("/api/v1/paper" to HttpResponse(200, emptySnapshotJson)))
        val s = client(http).paper()
        assertEquals(0.0, s.totalValue, 1e-9)
        assertTrue(s.positions.isEmpty())
        assertNull(s.nextSessionAt)
        assertNull(s.lastSession)
    }

    @Test fun `trade log parses newest first`() {
        val http = RoutingHttp(mapOf("/api/v1/paper/trades" to HttpResponse(200, tradesJson)))
        val trades = client(http).paperTrades()
        val t = trades.single()
        assertEquals("BUY", t.action)
        assertEquals("SPY", t.ticker)
        assertEquals(117.50, t.amount, 1e-9)
        assertEquals("Trend is up and cash was idle.", t.reason)
    }

    @Test fun `deposit posts the amount and returns the new snapshot`() {
        val http = RoutingHttp(mapOf("/api/v1/paper/deposit" to HttpResponse(200, snapshotJson)))
        val s = client(http).paperDeposit(50)
        assertEquals(155.04, s.totalValue, 1e-9)
        assertTrue(http.lastPostUrl!!.endsWith("/api/v1/paper/deposit"))
        assertTrue(http.lastPostBody!!.contains("\"amount\":50"))
    }

    @Test fun `a refused deposit explains itself in plain words`() {
        val http = RoutingHttp(
            mapOf("/api/v1/paper/deposit" to HttpResponse(400, """{"error":"amount must be 50 or 100"}""")),
        )
        val e = assertThrows(TraderException::class.java) { client(http).paperDeposit(75) }
        assertEquals("Amount must be 50 or 100", e.message)
    }

    @Test fun `act returns the session and snapshot, and waits for Hermes`() {
        val actJson = """
            {
              "session": {
                "at": "2026-12-14T13:50:00Z",
                "note": "Opened a small SPY position.",
                "decisions": [{"ticker": "SPY", "action": "buy"}, "TLT: hold"],
                "executed": [
                  {"id": "t2", "at": "2026-12-14T13:50:01Z", "action": "BUY", "ticker": "SPY",
                   "shares": 0.25, "price": 190.10, "amount": 47.53, "reason": "Trend is up."}
                ]
              },
              "snapshot": $snapshotJson
            }
        """.trimIndent()
        val http = RoutingHttp(mapOf("/api/v1/paper/act" to HttpResponse(200, actJson)))
        val r = client(http).paperAct()
        assertEquals("Opened a small SPY position.", r.session.note)
        assertEquals(2, r.session.decisions.size)
        assertEquals("t2", r.session.executed.single().id)
        assertEquals(155.04, r.snapshot.totalValue, 1e-9)
        assertEquals(300_000, http.lastPostTimeoutMs)
    }

    @Test fun `scorecard parses the three race lines`() {
        val scorecardJson = """
            {
              "race_start_date": "2026-12-14",
              "trading_days": 3,
              "window_days": 60,
              "real": {"value": 155.04, "return_pct": 0.0336},
              "shadow": {"value": 150.10, "return_pct": 0.0007},
              "spy_hold": {"value": 152.00, "return_pct": 0.0133}
            }
        """.trimIndent()
        val http = RoutingHttp(mapOf("/api/v1/paper/scorecard" to HttpResponse(200, scorecardJson)))
        val card = client(http).paperScorecard()
        assertEquals("2026-12-14", card.raceStartDate)
        assertEquals(3, card.tradingDays)
        assertEquals(60, card.windowDays)
        assertEquals(155.04, card.real.value, 1e-9)
        assertEquals(0.0336, card.real.returnPct, 1e-9)
        assertEquals(150.10, card.shadow.value, 1e-9)
        assertEquals(152.00, card.spyHold.value, 1e-9)
        assertEquals(0.0133, card.spyHold.returnPct, 1e-9)
    }

    @Test fun `scorecard parses the lab variants, crypto on its own base`() {
        val scorecardJson = """
            {
              "race_start_date": "2026-12-14",
              "trading_days": 3,
              "window_days": 60,
              "real": {"value": 155.04, "return_pct": 0.0336},
              "shadow": {"value": 150.10, "return_pct": 0.0007},
              "spy_hold": {"value": 152.00, "return_pct": 0.0133},
              "variants": [
                {"name": "champion", "value": 150.10, "return_pct": 0.0007, "trades": 4,
                 "win_rate": 0.5, "max_drawdown_pct": 0.01, "started_date": "2026-12-14",
                 "eligible": false},
                {"name": "crypto", "value": 80.50, "return_pct": 0.0733, "trades": 1,
                 "win_rate": null, "max_drawdown_pct": 0.0, "started_date": "2026-12-14",
                 "eligible": false}
              ]
            }
        """.trimIndent()
        val http = RoutingHttp(mapOf("/api/v1/paper/scorecard" to HttpResponse(200, scorecardJson)))
        val card = client(http).paperScorecard()
        assertEquals(2, card.variants.size)
        val champion = card.variants[0]
        assertEquals("champion", champion.name)
        assertEquals(4, champion.trades)
        assertEquals(0.5, champion.winRate!!, 1e-9)
        val crypto = card.variants[1]
        assertEquals("crypto", crypto.name)
        assertEquals(80.50, crypto.value, 1e-9)
        // The return is the server's, against the crypto book's own $75 base.
        assertEquals(0.0733, crypto.returnPct, 1e-9)
        assertNull(crypto.winRate)
    }

    private val labJson = """
        {
          "name": "crypto",
          "cash": 20.0,
          "value": 80.5,
          "base": 75.0,
          "return_pct": 0.0733,
          "positions": [
            {"ticker": "BTC-USD", "shares": 0.55, "avg_cost": 100.0, "price": 110.0,
             "pnl_pct": 0.1, "stop_price": 95.0}
          ],
          "trades": [
            {"id": "c1", "at": "2026-12-14T15:05:00Z", "action": "BUY", "ticker": "BTC-USD",
             "shares": 0.55, "price": 100.5, "amount": 55.28,
             "reason": "Bought by the system's crypto rules."}
          ],
          "day": {"buys_today": 1}
        }
    """.trimIndent()

    @Test fun `lab book parses with its bitcoin, its stop and its trades`() {
        val http = RoutingHttp(mapOf("/api/v1/paper/lab/crypto" to HttpResponse(200, labJson)))
        val book = client(http).paperLab("crypto")
        assertEquals("crypto", book.name)
        assertEquals(20.0, book.cash, 1e-9)
        assertEquals(80.5, book.value, 1e-9)
        assertEquals(75.0, book.base, 1e-9)
        assertEquals(0.0733, book.returnPct, 1e-9)
        val p = book.positions.single()
        assertEquals("BTC-USD", p.ticker)
        assertEquals(95.0, p.stopPrice!!, 1e-9)
        assertEquals(60.5, p.value, 1e-9) // derived: 0.55 shares at the live 110
        assertEquals(5.5, p.pnl, 1e-9) // derived: 0.55 × (110 − 100)
        assertEquals("Bought by the system's crypto rules.", book.trades.single().reason)
        assertEquals(1, book.day.buysToday)
    }

    @Test fun `lab position without a stop parses with a null stop`() {
        val json = """
            {
              "name": "tight", "cash": 60, "value": 100, "base": 100, "return_pct": 0,
              "positions": [
                {"ticker": "NVDA", "shares": 0.2, "avg_cost": 200, "price": 200,
                 "pnl_pct": 0, "stop_price": null}
              ],
              "trades": [], "day": {"buys_today": 0}
            }
        """.trimIndent()
        val http = RoutingHttp(mapOf("/api/v1/paper/lab/tight" to HttpResponse(200, json)))
        val book = client(http).paperLab("tight")
        assertNull(book.positions.single().stopPrice)
        assertTrue(book.trades.isEmpty())
    }

    @Test fun `an unknown lab book surfaces the server's words`() {
        val http = RoutingHttp(
            mapOf(
                "/api/v1/paper/lab/stranger" to
                    HttpResponse(404, """{"error":"no lab book named stranger"}"""),
            ),
        )
        val e = assertThrows(TraderException::class.java) { client(http).paperLab("stranger") }
        assertEquals("No lab book named stranger", e.message)
    }

    @Test fun `lab book names read as titles`() {
        assertEquals("Crypto", labBookTitle("crypto"))
        assertEquals("Champion", labBookTitle("champion"))
        assertEquals("Tight", labBookTitle("tight"))
        assertEquals("", labBookTitle(""))
    }

    @Test fun `scorecard before the race starts parses with a null date`() {        val scorecardJson = """
            {
              "race_start_date": null, "trading_days": 0, "window_days": 60,
              "real": {"value": 0, "return_pct": 0},
              "shadow": {"value": 0, "return_pct": 0},
              "spy_hold": {"value": 0, "return_pct": 0}
            }
        """.trimIndent()
        val http = RoutingHttp(mapOf("/api/v1/paper/scorecard" to HttpResponse(200, scorecardJson)))
        val card = client(http).paperScorecard()
        assertNull(card.raceStartDate)
        assertEquals(0, card.tradingDays)
    }

    @Test fun `paper money and share formatting`() {
        assertEquals("$155.04", Format.moneyExact(155.04))
        assertEquals("$1,234.50", Format.moneyExact(1234.5))
        assertEquals("+$5.04", Format.signedMoney(5.04))
        assertEquals("-$4.05", Format.signedMoney(-4.05))
        assertEquals("3", Format.shares(3.0))
        assertEquals("2.5", Format.shares(2.50))
        assertEquals("0.6446", Format.shares(0.6446))
    }
}
