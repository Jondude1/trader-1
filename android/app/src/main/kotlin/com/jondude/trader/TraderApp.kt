package com.jondude.trader

import android.app.Application
import android.content.Context
import com.jondude.trader.core.NexusClient
import com.jondude.trader.core.NexusResolver
import com.jondude.trader.core.ResultsClient
import com.jondude.trader.core.TraderException
import com.jondude.trader.core.UpdateChecker
import com.jondude.trader.core.UrlConnectionTransport
import com.jondude.trader.store.AppSettings
import com.jondude.trader.store.MyRunsStore
import com.jondude.trader.store.ResultsRepository
import com.jondude.trader.update.Updater
import java.io.File

class TraderApp : Application() {
    val container: AppContainer by lazy { AppContainer(this) }
}

/** Everything the screens share, built once per process. */
class AppContainer(context: Context) {
    private val http = UrlConnectionTransport(userAgent = "trader-1-android/${BuildConfig.VERSION_NAME}")
    val settings = AppSettings(context)
    val results = ResultsRepository(ResultsClient(http), File(context.filesDir, "latest.json"))
    val myRuns = MyRunsStore(File(context.filesDir, "my-runs.json"))
    val updater = Updater(
        context = context.applicationContext,
        checker = UpdateChecker(http),
        installedVersionCode = BuildConfig.VERSION_CODE,
        lastCheck = { settings.lastUpdateCheck },
        setLastCheck = { settings.lastUpdateCheck = it },
    )

    /**
     * The resolved trader-service client, kept for the life of the process so
     * ordinary actions don't re-probe. Cleared by [resetNexus] when the user
     * asks to try again, so that gesture genuinely re-resolves.
     */
    @Volatile
    private var cachedNexus: NexusClient? = null

    /**
     * A client for the trader service on Nexus, resolved by health-probing an
     * ordered candidate list: the saved manual override (if any), the address
     * discovery last succeeded on (if any), then the house addresses. The
     * first candidate that actually answers as the trader service wins — a
     * stale or wrong override is probed first but never trusted blindly, so
     * it can't strand the app while the house service is reachable. The saved
     * override itself is left untouched; it simply loses when it doesn't
     * answer. Blocking (network probes) — call it off the main thread.
     */
    fun nexus(): NexusClient {
        cachedNexus?.let { return it }
        val resolved = resolveNexus()
        cachedNexus = resolved
        return resolved
    }

    /** Forget the resolved client; the next [nexus] call probes every candidate afresh. */
    fun resetNexus() {
        cachedNexus = null
    }

    private fun resolveNexus(): NexusClient {
        val s = settings.nexus.value
        // Normalize the hand-typed override the same way NexusClient would.
        // An override too malformed to normalize is skipped as a candidate
        // rather than failing the whole resolution.
        val overrideBase = if (s.hasOverride) {
            runCatching { NexusClient.normalize(s.address) }.getOrNull()
        } else {
            null
        }
        val candidates = buildList {
            if (overrideBase != null) {
                add(NexusResolver.Candidate(overrideBase, NexusResolver.OVERRIDE_PROBE_TIMEOUT_MS))
            }
            if (s.autoBaseUrl.isNotBlank()) add(NexusResolver.Candidate(s.autoBaseUrl))
            NexusResolver.HOUSE_ENDPOINTS.forEach { add(NexusResolver.Candidate(it)) }
        }.distinctBy { it.baseUrl }
        val winner = NexusResolver(http).resolve(candidates)
            ?: throw TraderException(
                "Couldn't reach the trader service on Nexus. " +
                    "Check that Tailscale is on, or that you're on your home network.",
            )
        return if (winner == overrideBase) {
            NexusClient(s.address, s.token.ifBlank { null }, http)
        } else {
            settings.saveAutoBaseUrl(winner)
            NexusClient(winner, null, http)
        }
    }
}
