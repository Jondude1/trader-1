package com.jondude.trader.core

import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import java.io.IOException

/** Something went wrong that the person should be told about, in plain words. */
class TraderException(message: String, cause: Throwable? = null) : Exception(message, cause)

/** Where the daily results live: the `results` branch of the public repo. */
object Feed {
    const val OWNER = "Jondude1"
    const val REPO = "trader-1"
    const val LATEST_URL = "https://raw.githubusercontent.com/$OWNER/$REPO/results/latest.json"
    const val RELEASES_URL = "https://api.github.com/repos/$OWNER/$REPO/releases/latest"
}

/** Reads the daily results file. No account or token: the repo is public. */
class ResultsClient(
    private val http: HttpTransport,
    private val url: String = Feed.LATEST_URL,
    private val json: Json = TraderJson,
) {
    fun fetchText(): String {
        val res = try {
            // A query string sidesteps stale copies in caches between the phone and GitHub.
            http.get("$url?t=${System.currentTimeMillis() / 60_000}")
        } catch (e: IOException) {
            throw TraderException("Couldn't reach GitHub. Check the connection and try again.", e)
        }
        if (res.code == 404) {
            throw TraderException(
                "No results are published yet. They appear after the first evening run on GitHub.",
            )
        }
        if (!res.ok) throw TraderException("GitHub answered with error ${res.code}. Try again shortly.")
        parse(res.body) // reject a broken file before anyone caches it
        return res.body
    }

    fun parse(text: String): ResultsBundle = parseBundle(text, json)
}

fun parseBundle(text: String, json: Json = TraderJson): ResultsBundle {
    val bundle = try {
        json.decodeFromString(ResultsBundle.serializer(), text)
    } catch (e: SerializationException) {
        throw TraderException("The results file couldn't be read (${e.message?.take(120)}).", e)
    } catch (e: IllegalArgumentException) {
        throw TraderException("The results file couldn't be read (${e.message?.take(120)}).", e)
    }
    if (bundle.schema > SUPPORTED_SCHEMA) {
        throw TraderException("These results need a newer version of the app. Update it in Settings.")
    }
    return bundle
}

/**
 * Talks to `trader serve` on Nexus (or any machine) to run new backtests.
 *
 * The address is whatever the person typed: `nexus`, `100.101.102.103`,
 * `nexus:8770` or a full `http://` URL all work.
 */
class NexusClient(
    address: String,
    private val token: String? = null,
    private val http: HttpTransport,
    private val json: Json = TraderJson,
) {
    val baseUrl: String = normalize(address)

    fun health(): Health = get("/api/v1/health", Health.serializer())

    fun strategies(): List<StrategyInfo> = get("/api/v1/strategies", StrategyList.serializer()).strategies

    fun log(): LogSummary = get("/api/v1/log", LogSummary.serializer())

    /** Runs can take a minute or two for a big walk-forward, so this waits up to five. */
    fun run(request: RunRequest): Run {
        val body = json.encodeToString(RunRequest.serializer(), request)
        val res = call { http.post(baseUrl + "/api/v1/runs", body, headers(), readTimeoutMs = 300_000) }
        return decode(res, Run.serializer())
    }

    /** The paper account as Nexus last priced it. */
    fun paper(): PaperSnapshot = get("/api/v1/paper", PaperSnapshot.serializer())

    /** The paper trade log, newest first. */
    fun paperTrades(limit: Int = 50): List<PaperTrade> =
        get("/api/v1/paper/trades?limit=$limit", PaperTrades.serializer()).trades

    /** Adds fake money — [amount] is 50 or 100, the only two taps the app offers. */
    fun paperDeposit(amount: Int): PaperSnapshot {
        val body = json.encodeToString(PaperDepositRequest.serializer(), PaperDepositRequest(amount))
        val res = call { http.post(baseUrl + "/api/v1/paper/deposit", body, headers()) }
        return decode(res, PaperSnapshot.serializer())
    }

    /** Asks Hermes for a trading session now. Thinking takes a while, so this waits up to five. */
    fun paperAct(): PaperActResponse {
        val res = call { http.post(baseUrl + "/api/v1/paper/act", "{}", headers(), readTimeoutMs = 300_000) }
        return decode(res, PaperActResponse.serializer())
    }

    /** The Playbook v3 race scorecard: Hermes vs the signals alone vs holding SPY. */
    fun paperScorecard(): PaperScorecard = get("/api/v1/paper/scorecard", PaperScorecard.serializer())

    /** One lab book in full (Playbook v7): its positions, stops and trade log. */
    fun paperLab(name: String): PaperLabBook = get("/api/v1/paper/lab/$name", PaperLabBook.serializer())

    private fun <T> get(path: String, serializer: kotlinx.serialization.KSerializer<T>): T =
        decode(call { http.get(baseUrl + path, headers()) }, serializer)

    private fun headers(): Map<String, String> =
        if (token.isNullOrBlank()) emptyMap() else mapOf("Authorization" to "Bearer ${token.trim()}")

    private fun call(block: () -> HttpResponse): HttpResponse =
        try {
            block()
        } catch (e: java.net.SocketTimeoutException) {
            throw TraderException("Nexus took too long to answer. Is the trader service running?", e)
        } catch (e: IOException) {
            throw TraderException(
                "Couldn't reach Nexus at $baseUrl. Check that Tailscale is on and the service is running.",
                e,
            )
        }

    private fun <T> decode(res: HttpResponse, serializer: kotlinx.serialization.KSerializer<T>): T {
        if (!res.ok) {
            val reason = runCatching { json.decodeFromString(ApiError.serializer(), res.body).error }
                .getOrNull()
            throw TraderException(
                when {
                    res.code == 401 -> "Nexus wants an access token. Add the right one in Settings."
                    reason != null -> reason.replaceFirstChar { it.uppercase() }
                    else -> "Nexus answered with error ${res.code}."
                },
            )
        }
        return try {
            json.decodeFromString(serializer, res.body)
        } catch (e: SerializationException) {
            throw TraderException("Nexus sent something this app doesn't understand. Is it the trader service?", e)
        } catch (e: IllegalArgumentException) {
            throw TraderException("Nexus sent something this app doesn't understand. Is it the trader service?", e)
        }
    }

    companion object {
        const val DEFAULT_PORT = 8770

        fun normalize(address: String): String {
            var a = address.trim().trimEnd('/')
            if (a.isEmpty()) throw TraderException("Add the Nexus address in Settings first.")
            if (!a.startsWith("http://") && !a.startsWith("https://")) a = "http://$a"
            val afterScheme = a.substringAfter("://")
            val hostPort = afterScheme.substringBefore('/')
            if (hostPort.isEmpty() || hostPort.any { it.isWhitespace() }) {
                throw TraderException("\"$address\" doesn't look like an address.")
            }
            val hasPort = if (hostPort.startsWith("[")) {
                hostPort.substringAfter("]").startsWith(":")
            } else {
                hostPort.contains(':')
            }
            if (!hasPort) a = a.replaceFirst(hostPort, "$hostPort:$DEFAULT_PORT")
            return a
        }
    }
}
