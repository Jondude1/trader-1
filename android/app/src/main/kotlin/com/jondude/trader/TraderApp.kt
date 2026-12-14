package com.jondude.trader

import android.app.Application
import android.content.Context
import com.jondude.trader.core.NexusClient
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

    /** A client for the trader service on Nexus, or a friendly error when it isn't set up. */
    fun nexus(): NexusClient {
        val s = settings.nexus.value
        if (!s.configured) throw TraderException("Add the Nexus address in Settings first.")
        return NexusClient(s.address, s.token.ifBlank { null }, http)
    }
}
