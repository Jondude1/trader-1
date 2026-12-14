package com.jondude.trader.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.IOException

/** Routes each URL to a canned answer and remembers the order it was asked in. */
private class RoutingHttp(
    private val answers: Map<String, HttpResponse>,
    private val failing: Set<String> = emptySet(),
) : HttpTransport {
    val requested = mutableListOf<String>()
    val requestedTimeouts = mutableListOf<Int>()

    override fun get(url: String, headers: Map<String, String>, readTimeoutMs: Int): HttpResponse {
        requested += url
        requestedTimeouts += readTimeoutMs
        val base = answers.keys.firstOrNull { url.startsWith(it) }
            ?: throw IOException("no route to $url")
        if (base in failing) throw IOException("unreachable")
        return answers.getValue(base)
    }

    override fun post(url: String, json: String, headers: Map<String, String>, readTimeoutMs: Int): HttpResponse =
        get(url, headers, readTimeoutMs)
}

class NexusResolverTest {
    private val health = """{"ok":true,"service":"trader","version":"0.1.0","schema":1,"source":"yahoo"}"""

    private fun ok() = HttpResponse(200, health)

    @Test fun `the house endpoints are tailnet first then LAN on port 8772`() {
        assertEquals(
            listOf("http://100.65.202.81:8772", "http://192.168.4.51:8772"),
            NexusResolver.HOUSE_ENDPOINTS,
        )
    }

    @Test fun `tailnet is tried first and wins when it answers`() {
        val http = RoutingHttp(
            mapOf(
                NexusResolver.TAILNET_BASE_URL to ok(),
                NexusResolver.LAN_BASE_URL to ok(),
            ),
        )
        assertEquals(NexusResolver.TAILNET_BASE_URL, NexusResolver(http).resolve())
        assertEquals(
            listOf(NexusResolver.TAILNET_BASE_URL + "/api/v1/health"),
            http.requested,
        )
    }

    @Test fun `falls back to the LAN address when tailnet does not answer`() {
        val http = RoutingHttp(
            mapOf(
                NexusResolver.TAILNET_BASE_URL to ok(),
                NexusResolver.LAN_BASE_URL to ok(),
            ),
            failing = setOf(NexusResolver.TAILNET_BASE_URL),
        )
        assertEquals(NexusResolver.LAN_BASE_URL, NexusResolver(http).resolve())
        assertEquals(
            listOf(
                NexusResolver.TAILNET_BASE_URL + "/api/v1/health",
                NexusResolver.LAN_BASE_URL + "/api/v1/health",
            ),
            http.requested,
        )
    }

    @Test fun `an answer that is not the trader service does not count`() {
        val http = RoutingHttp(
            mapOf(
                NexusResolver.TAILNET_BASE_URL to HttpResponse(200, """{"ok":true,"service":"something-else"}"""),
                NexusResolver.LAN_BASE_URL to ok(),
            ),
        )
        assertEquals(NexusResolver.LAN_BASE_URL, NexusResolver(http).resolve())
    }

    @Test fun `fails with null when neither address answers`() {
        val http = RoutingHttp(
            mapOf(
                NexusResolver.TAILNET_BASE_URL to HttpResponse(404, "nope"),
                NexusResolver.LAN_BASE_URL to ok(),
            ),
            failing = setOf(NexusResolver.LAN_BASE_URL),
        )
        assertNull(NexusResolver(http).resolve())
        assertEquals(2, http.requested.size)
    }

    @Test fun `arbitrary candidates are probed in the order given and the first healthy one wins`() {
        val first = "http://10.0.0.1:9000"
        val second = "http://10.0.0.2:9000"
        val http = RoutingHttp(mapOf(first to ok(), second to ok()))
        val winner = NexusResolver(http).resolve(
            listOf(
                NexusResolver.Candidate(second),
                NexusResolver.Candidate(first),
            ),
        )
        assertEquals(second, winner)
        assertEquals(listOf(second + "/api/v1/health"), http.requested)
    }

    @Test fun `a dead first candidate is skipped for the next one`() {
        val dead = "http://100.65.202.81:8770" // accepts nothing this app understands: the connection fails
        val house = NexusResolver.TAILNET_BASE_URL
        val http = RoutingHttp(
            mapOf(dead to ok(), house to ok()),
            failing = setOf(dead),
        )
        val winner = NexusResolver(http).resolve(
            listOf(
                NexusResolver.Candidate(dead, NexusResolver.OVERRIDE_PROBE_TIMEOUT_MS),
                NexusResolver.Candidate(house),
            ),
        )
        assertEquals(house, winner)
        assertEquals(
            listOf(dead + "/api/v1/health", house + "/api/v1/health"),
            http.requested,
        )
    }

    @Test fun `a candidate answering as a different service is skipped, not trusted`() {
        val staleOverride = "http://100.65.202.81:8770" // something else on Nexus lives here
        val house = NexusResolver.TAILNET_BASE_URL
        val http = RoutingHttp(
            mapOf(
                staleOverride to HttpResponse(200, """{"ok":true,"service":"echomuse"}"""),
                house to ok(),
            ),
        )
        val winner = NexusResolver(http).resolve(
            listOf(
                NexusResolver.Candidate(staleOverride, NexusResolver.OVERRIDE_PROBE_TIMEOUT_MS),
                NexusResolver.Candidate(house),
            ),
        )
        assertEquals(house, winner)
    }

    @Test fun `each candidate is probed with its own timeout`() {
        val override = "http://10.0.0.9:8770"
        val house = NexusResolver.LAN_BASE_URL
        val http = RoutingHttp(
            mapOf(override to ok(), house to ok()),
            failing = setOf(override),
        )
        NexusResolver(http).resolve(
            listOf(
                NexusResolver.Candidate(override, NexusResolver.OVERRIDE_PROBE_TIMEOUT_MS),
                NexusResolver.Candidate(house),
            ),
        )
        assertEquals(
            listOf(NexusResolver.OVERRIDE_PROBE_TIMEOUT_MS, NexusResolver.PROBE_TIMEOUT_MS),
            http.requestedTimeouts,
        )
    }

    @Test fun `no candidate answering means null for an arbitrary list too`() {
        val a = "http://10.0.0.1:9000"
        val b = "http://10.0.0.2:9000"
        val http = RoutingHttp(
            mapOf(a to ok(), b to ok()),
            failing = setOf(a, b),
        )
        assertNull(
            NexusResolver(http).resolve(
                listOf(NexusResolver.Candidate(a), NexusResolver.Candidate(b)),
            ),
        )
        assertEquals(2, http.requested.size)
    }
}
