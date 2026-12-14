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
     * A client for the trader service on Nexus. With a manual override saved
     * it uses that address and token; otherwise it uses the address automatic
     * discovery found last time, or finds it now and remembers the winner.
     * Blocking (network probes) — call it off the main thread.
     */
    fun nexus(): NexusClient {
        val s = settings.nexus.value
        if (s.hasOverride) return NexusClient(s.address, s.token.ifBlank { null }, http)
        if (s.autoBaseUrl.isNotBlank()) return NexusClient(s.autoBaseUrl, null, http)
        val found = NexusResolver(http).resolve()
            ?: throw TraderException(
                "Couldn't reach the trader service on Nexus. " +
                    "Check that Tailscale is on, or that you're on your home network.",
            )
        settings.saveAutoBaseUrl(found)
        return NexusClient(found, null, http)
    }
}
