package com.jondude.trader.store

import com.jondude.trader.core.Run
import com.jondude.trader.core.TraderJson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.builtins.ListSerializer
import java.io.File

/**
 * Runs started from this phone, newest first. Nexus also writes each one to
 * the research log, so this list is a convenience, not the record.
 */
class MyRunsStore(private val file: File, private val limit: Int = 30) {
    private val serializer = ListSerializer(Run.serializer())
    private val _runs = MutableStateFlow<List<Run>>(emptyList())
    val runs: StateFlow<List<Run>> = _runs.asStateFlow()

    suspend fun load() = withContext(Dispatchers.IO) {
        if (!file.exists()) return@withContext
        _runs.value = runCatching { TraderJson.decodeFromString(serializer, file.readText()) }.getOrDefault(emptyList())
    }

    suspend fun add(run: Run) = save(listOf(run) + _runs.value.filterNot { it.id == run.id })

    suspend fun remove(id: String) = save(_runs.value.filterNot { it.id == id })

    private suspend fun save(list: List<Run>) = withContext(Dispatchers.IO) {
        val kept = list.take(limit)
        _runs.value = kept
        file.parentFile?.mkdirs()
        val tmp = File(file.path + ".tmp")
        tmp.writeText(TraderJson.encodeToString(serializer, kept))
        if (!tmp.renameTo(file)) {
            file.writeText(tmp.readText())
            tmp.delete()
        }
    }
}
