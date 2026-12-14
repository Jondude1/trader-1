package com.jondude.trader.store

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * How the app reaches the trader service on Nexus. Kept on the phone only.
 *
 * By default there is nothing to set up: the app finds the service by
 * itself and remembers where it answered in [NexusSettings.autoBaseUrl].
 * [NexusSettings.address]/[NexusSettings.token] are an optional manual
 * override for a service running somewhere else.
 */
data class NexusSettings(
    val address: String = "",
    val token: String = "",
    val autoBaseUrl: String = "",
) {
    /** A hand-typed address is saved: use it (and its token) instead of automatic discovery. */
    val hasOverride: Boolean get() = address.isNotBlank()

    /** Automatic discovery counts as configured: there is no setup step left to do. */
    val configured: Boolean get() = true
}

class AppSettings(private val prefs: SharedPreferences) {
    constructor(context: Context) : this(context.getSharedPreferences("settings", Context.MODE_PRIVATE))

    private val _nexus = MutableStateFlow(read())
    val nexus: StateFlow<NexusSettings> = _nexus.asStateFlow()

    fun saveNexus(address: String, token: String) {
        prefs.edit().putString(KEY_ADDRESS, address.trim()).putString(KEY_TOKEN, token.trim()).apply()
        _nexus.value = read()
    }

    /** Drop the manual override and go back to finding the service automatically. */
    fun clearOverride() {
        prefs.edit().remove(KEY_ADDRESS).remove(KEY_TOKEN).apply()
        _nexus.value = read()
    }

    /** Remember where automatic discovery last found the service. */
    fun saveAutoBaseUrl(baseUrl: String) {
        prefs.edit().putString(KEY_AUTO_BASE_URL, baseUrl).apply()
        _nexus.value = read()
    }

    var lastUpdateCheck: Long
        get() = prefs.getLong(KEY_UPDATE_CHECK, 0L)
        set(value) = prefs.edit().putLong(KEY_UPDATE_CHECK, value).apply()

    private fun read() = NexusSettings(
        address = prefs.getString(KEY_ADDRESS, "").orEmpty(),
        token = prefs.getString(KEY_TOKEN, "").orEmpty(),
        autoBaseUrl = prefs.getString(KEY_AUTO_BASE_URL, "").orEmpty(),
    )

    private companion object {
        const val KEY_ADDRESS = "nexus_address"
        const val KEY_TOKEN = "nexus_token"
        const val KEY_AUTO_BASE_URL = "nexus_auto_base_url"
        const val KEY_UPDATE_CHECK = "last_update_check"
    }
}
