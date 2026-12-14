package com.jondude.trader.core

import com.sun.net.httpserver.HttpServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.net.InetSocketAddress

/** Talks to a real local HTTP server standing in for `trader serve`. */
class NexusClientTest {
    private lateinit var server: HttpServer
    private var lastAuth: String? = null
    private var lastBody: String = ""
    private val run = parseBundle(fixtureText()).runs.first()

    @Before fun start() {
        server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        fun reply(code: Int, body: String) = { ex: com.sun.net.httpserver.HttpExchange ->
            lastAuth = ex.requestHeaders.getFirst("Authorization")
            lastBody = ex.requestBody.readBytes().decodeToString()
            val bytes = body.toByteArray()
            ex.sendResponseHeaders(code, bytes.size.toLong())
            ex.responseBody.use { it.write(bytes) }
        }
        server.createContext(
            "/api/v1/health",
            reply(200, """{"ok":true,"service":"trader","version":"0.1.0","schema":1,"periods":["research"]}"""),
        )
        server.createContext(
            "/api/v1/strategies",
            reply(200, """{"strategies":[{"name":"sma_trend","summary":"Trend","params":[{"name":"lookback","default":200}]}]}"""),
        )
        server.createContext("/api/v1/log", reply(200, """{"runs":4,"variants":3,"test_uses":0,"recent":[]}"""))
        val runJson = TraderJson.encodeToString(Run.serializer(), run)
        server.createContext("/api/v1/runs", reply(200, runJson))
        server.createContext("/bad", reply(400, """{"error":"split must be research"}"""))
        server.start()
    }

    @After fun stop() = server.stop(0)

    private fun client(token: String? = null) =
        NexusClient("127.0.0.1:${server.address.port}", token, UrlConnectionTransport())

    @Test fun `health, strategies and log`() {
        val c = client()
        assertEquals("trader", c.health().service)
        assertEquals("sma_trend", c.strategies().single().name)
        assertEquals(200, c.strategies().single().params.single().default.content.toInt())
        assertEquals(4, c.log().runs)
    }

    @Test fun `runs a backtest and sends the token`() {
        val result = client(token = " s3cret ").run(RunRequest(kind = "backtest", tickers = listOf("SPY"), strategy = "sma_trend"))
        assertEquals(run.title, result.title)
        assertEquals("Bearer s3cret", lastAuth)
        assertTrue(lastBody.contains("\"half_spread_bps\":1.0"))
    }

    @Test fun `server errors come back in plain words`() {
        val c = NexusClient("http://127.0.0.1:${server.address.port}/bad", null, UrlConnectionTransport())
        val e = assertThrows(TraderException::class.java) { c.health() }
        assertEquals(TraderException::class.java, e.javaClass)
    }

    @Test fun `unreachable server explains itself`() {
        server.stop(0)
        val e = assertThrows(TraderException::class.java) { client().health() }
        assertTrue(e.message!!.startsWith("Couldn't reach Nexus"))
    }

    @Test fun `401 asks for a token`() {
        val c = NexusClient("x", null, FakeHttp(HttpResponse(401, """{"error":"missing"}""")))
        assertTrue(assertThrows(TraderException::class.java) { c.health() }.message!!.contains("access token"))
        val d = NexusClient("x", null, FakeHttp(HttpResponse(400, """{"error":"split must be research"}""")))
        assertEquals("Split must be research", assertThrows(TraderException::class.java) { d.health() }.message)
        val e = NexusClient("x", null, FakeHttp(HttpResponse(200, "<html>")))
        assertTrue(assertThrows(TraderException::class.java) { e.health() }.message!!.contains("doesn't understand"))
    }

    @Test fun `addresses are normalized`() {
        assertEquals("http://nexus:8770", NexusClient.normalize("nexus"))
        assertEquals("http://nexus:9000", NexusClient.normalize(" nexus:9000/ "))
        assertEquals("https://n.tail.ts.net:8770", NexusClient.normalize("https://n.tail.ts.net"))
        assertEquals("http://100.64.1.2:8770", NexusClient.normalize("100.64.1.2"))
        assertEquals("http://[fd7a::1]:8770", NexusClient.normalize("[fd7a::1]"))
        assertThrows(TraderException::class.java) { NexusClient.normalize("  ") }
        assertThrows(TraderException::class.java) { NexusClient.normalize("two words") }
    }
}
