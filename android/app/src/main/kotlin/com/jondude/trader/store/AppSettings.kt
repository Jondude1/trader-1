package com.jondude.trader.store

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Where the trader service runs, and how to get in. Kept on the phone only. */
data class NexusSettings(val address: String = "", val token: String = "") {
    val configured: Boolean get() = address.isNotBlank()
}

class AppSettings(private val prefs: SharedPreferences) {
    constructor(context: Context) : this(context.getSharedPreferences("settings", Context.MODE_PRIVATE))

    private val _nexus = MutableStateFlow(read())
    val nexus: StateFlow<NexusSettings> = _nexus.asStateFlow()

    fun saveNexus(address: String, token: String) {
        prefs.edit().putString(KEY_ADDRESS, address.trim()).putString(KEY_TOKEN, token.trim()).apply()
        _nexus.value = read()
    }

    var lastUpdateCheck: Long
        get() = prefs.getLong(KEY_UPDATE_CHECK, 0L)
        set(value) = prefs.edit().putLong(KEY_UPDATE_CHECK, value).apply()

    private fun read() = NexusSettings(
        address = prefs.getString(KEY_ADDRESS, "").orEmpty(),
        token = prefs.getString(KEY_TOKEN, "").orEmpty(),
    )

    private companion object {
        const val KEY_ADDRESS = "nexus_address"
        const val KEY_TOKEN = "nexus_token"
        const val KEY_UPDATE_CHECK = "last_update_check"
    }
}
