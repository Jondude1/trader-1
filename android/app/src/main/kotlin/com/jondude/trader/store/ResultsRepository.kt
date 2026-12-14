package com.jondude.trader.store

import com.jondude.trader.core.ResultsBundle
import com.jondude.trader.core.ResultsClient
import com.jondude.trader.core.TraderException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException

data class ResultsState(
    val bundle: ResultsBundle? = null,
    val refreshing: Boolean = false,
    val error: String? = null,
    /** When this phone last fetched the file (millis), for "checked just now" style text. */
    val fetchedAt: Long? = null,
)

/**
 * The daily results, fetched from GitHub and kept on the phone so the app
 * opens instantly and still works with no signal.
 */
class ResultsRepository(private val client: ResultsClient, private val cache: File) {
    private val _state = MutableStateFlow(ResultsState())
    val state: StateFlow<ResultsState> = _state.asStateFlow()

    suspend fun loadCached() = withContext(Dispatchers.IO) {
        if (!cache.exists() || _state.value.bundle != null) return@withContext
        val bundle = runCatching { client.parse(cache.readText()) }.getOrNull()
        if (bundle != null) _state.update { it.copy(bundle = bundle, fetchedAt = cache.lastModified()) }
    }

    suspend fun refresh() = withContext(Dispatchers.IO) {
        _state.update { it.copy(refreshing = true, error = null) }
        try {
            val text = client.fetchText()
            val bundle = client.parse(text)
            writeAtomically(text)
            _state.update { ResultsState(bundle = bundle, fetchedAt = System.currentTimeMillis()) }
        } catch (e: TraderException) {
            _state.update { it.copy(refreshing = false, error = e.message) }
        } catch (e: IOException) {
            _state.update { it.copy(refreshing = false, error = "Couldn't save the results on this phone.") }
        }
    }

    private fun writeAtomically(text: String) {
        cache.parentFile?.mkdirs()
        val tmp = File(cache.path + ".tmp")
        tmp.writeText(text)
        if (!tmp.renameTo(cache)) {
            cache.writeText(text)
            tmp.delete()
        }
    }
}
