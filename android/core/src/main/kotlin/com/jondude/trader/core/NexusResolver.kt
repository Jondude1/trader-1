package com.jondude.trader.core

import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import java.io.IOException

/**
 * Finds the trader service on Nexus without anyone typing an address.
 *
 * The service runs on Nexus at a fixed port on two well-known addresses:
 * the Tailscale address (works from anywhere) and the home LAN address.
 * They are probed in that order and the first one that answers
 * `GET /api/v1/health` with a real trader health payload wins.
 */
class NexusResolver(
    private val http: HttpTransport,
    private val json: Json = TraderJson,
    private val endpoints: List<String> = HOUSE_ENDPOINTS,
) {
    /** The first reachable base URL, or null when Nexus answers on neither address. */
    fun resolve(): String? {
        for (base in endpoints) {
            if (answers(base)) return base
        }
        return null
    }

    private fun answers(baseUrl: String): Boolean {
        val res = try {
            http.get(baseUrl + HEALTH_PATH, readTimeoutMs = PROBE_TIMEOUT_MS)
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

        /** Probe order matters: Tailscale first, home LAN second. */
        val HOUSE_ENDPOINTS: List<String> = listOf(TAILNET_BASE_URL, LAN_BASE_URL)
    }
}
