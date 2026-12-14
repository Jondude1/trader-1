package com.jondude.trader.core

import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import java.io.IOException

/**
 * Finds the trader service by probing candidate addresses in order.
 *
 * A candidate only counts when it answers `GET /api/v1/health` with a real
 * trader health payload — a machine that accepts the connection but speaks
 * some other protocol (the trap a stale hand-typed address falls into) is
 * skipped, so a wrong saved address can never strand the app while the real
 * service is reachable somewhere else on the list.
 *
 * The house service runs on Nexus at a fixed port on two well-known
 * addresses: the Tailscale address (works from anywhere) and the home LAN
 * address. Those are the default candidates; callers may probe any ordered
 * list (a saved override first, the last-known-good address, then the house
 * addresses) via [resolve] with [Candidate]s.
 */
class NexusResolver(
    private val http: HttpTransport,
    private val json: Json = TraderJson,
    private val endpoints: List<String> = HOUSE_ENDPOINTS,
) {
    /** One address worth probing, with the read timeout to give its health check. */
    data class Candidate(val baseUrl: String, val timeoutMs: Int = PROBE_TIMEOUT_MS)

    /** The first of the default house endpoints that answers, or null when none does. */
    fun resolve(): String? = resolve(endpoints.map { Candidate(it) })

    /** The first of [candidates] that answers, in list order, or null when none does. */
    fun resolve(candidates: List<Candidate>): String? {
        for (candidate in candidates) {
            if (answers(candidate)) return candidate.baseUrl
        }
        return null
    }

    private fun answers(candidate: Candidate): Boolean {
        val res = try {
            http.get(candidate.baseUrl + HEALTH_PATH, readTimeoutMs = candidate.timeoutMs)
        } catch (e: IOException) {
            return false
        }
        if (!res.ok) return false
        val health = try {
            json.decodeFromString(Health.serializer(), res.body)
        } catch (e: SerializationException) {
            return false
        } catch (e: IllegalArgumentException) {
            return false
        }
        return health.ok && health.service == "trader"
    }

    companion object {
        const val SERVICE_PORT = 8772
        const val TAILNET_BASE_URL = "http://100.65.202.81:8772"
        const val LAN_BASE_URL = "http://192.168.4.51:8772"
        const val HEALTH_PATH = "/api/v1/health"
        const val PROBE_TIMEOUT_MS = 5_000

        /** A saved hand-typed address gets a shorter leash: it is a guess, the house addresses are not. */
        const val OVERRIDE_PROBE_TIMEOUT_MS = 2_000

        /** Probe order matters: Tailscale first, home LAN second. */
        val HOUSE_ENDPOINTS: List<String> = listOf(TAILNET_BASE_URL, LAN_BASE_URL)
    }
}
