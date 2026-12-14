package com.jondude.trader.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.jondude.trader.TraderApp
import com.jondude.trader.core.Health
import com.jondude.trader.core.LogSummary
import com.jondude.trader.core.Run
import com.jondude.trader.core.RunForm
import com.jondude.trader.core.StrategyInfo
import com.jondude.trader.core.TraderException
import com.jondude.trader.core.UpdateInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** The "New run" screen: the form, the strategies Nexus offers, and a run in progress. */
data class NewRunState(
    val form: RunForm = RunForm(),
    val strategies: List<StrategyInfo> = emptyList(),
    val health: Health? = null,
    val loadingStrategies: Boolean = false,
    val connectError: String? = null,
    val problems: List<String> = emptyList(),
    val running: Boolean = false,
    val runError: String? = null,
)

/** The research log as Nexus sees it right now (fresher than the published copy). */
data class LiveLogState(val log: LogSummary? = null, val loading: Boolean = false, val error: String? = null)

sealed interface ConnectionTest {
    data object Idle : ConnectionTest
    data object Testing : ConnectionTest
    data class Ok(val health: Health) : ConnectionTest
    data class Failed(val message: String) : ConnectionTest
}

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val c = (app as TraderApp).container

    val results = c.results.state
    val myRuns = c.myRuns.runs
    val nexus = c.settings.nexus
    val update = c.updater.state

    private val _newRun = MutableStateFlow(NewRunState())
    val newRun: StateFlow<NewRunState> = _newRun.asStateFlow()

    private val _liveLog = MutableStateFlow(LiveLogState())
    val liveLog: StateFlow<LiveLogState> = _liveLog.asStateFlow()

    private val _connection = MutableStateFlow<ConnectionTest>(ConnectionTest.Idle)
    val connection: StateFlow<ConnectionTest> = _connection.asStateFlow()

    /** Set when a run finishes, so the screen can open it. Cleared once shown. */
    private val _finishedRun = MutableStateFlow<String?>(null)
    val finishedRun: StateFlow<String?> = _finishedRun.asStateFlow()

    init {
        viewModelScope.launch {
            c.results.loadCached()
            c.myRuns.load()
            c.results.refresh()
        }
    }

    fun refreshResults() {
        viewModelScope.launch { c.results.refresh() }
    }

    fun onResume() {
        viewModelScope.launch { c.updater.checkQuietly() }
    }

    fun checkForUpdates() {
        viewModelScope.launch { c.updater.check() }
    }

    fun installUpdate(info: UpdateInfo) {
        viewModelScope.launch { c.updater.downloadAndInstall(info) }
    }

    fun updateLater() = c.updater.later()

    fun findRun(id: String): Run? =
        myRuns.value.firstOrNull { it.id == id } ?: results.value.bundle?.runs?.firstOrNull { it.id == id }

    fun isMine(id: String): Boolean = myRuns.value.any { it.id == id }

    fun forgetRun(id: String) {
        viewModelScope.launch { c.myRuns.remove(id) }
    }

    fun saveNexus(address: String, token: String) {
        c.settings.saveNexus(address, token)
        resetNexusState()
    }

    /** Drop the manual override in Settings and go back to automatic discovery. */
    fun useAutomatic() {
        c.settings.clearOverride()
        resetNexusState()
    }

    private fun resetNexusState() {
        c.resetNexus()
        _connection.value = ConnectionTest.Idle
        _newRun.update { it.copy(strategies = emptyList(), health = null, connectError = null) }
        _liveLog.value = LiveLogState()
    }

    fun testConnection() {
        _connection.value = ConnectionTest.Testing
        viewModelScope.launch {
            _connection.value = try {
                ConnectionTest.Ok(
                    withContext(Dispatchers.IO) {
                        c.resetNexus() // a test means it: probe every candidate afresh
                        c.nexus().health()
                    },
                )
            } catch (e: TraderException) {
                ConnectionTest.Failed(e.message ?: "Couldn't reach Nexus.")
            }
        }
    }

    /** Ask Nexus which strategies it has, once per visit to the form. */
    fun loadStrategies(force: Boolean = false) {
        val s = _newRun.value
        if (!nexus.value.configured || s.loadingStrategies) return
        if (!force && s.strategies.isNotEmpty()) return
        _newRun.update { it.copy(loadingStrategies = true, connectError = null) }
        viewModelScope.launch {
            try {
                val (health, list) = withContext(Dispatchers.IO) {
                    if (force) c.resetNexus() // "try again" re-resolves instead of reusing the cached client
                    val client = c.nexus()
                    client.health() to client.strategies()
                }
                _newRun.update { st ->
                    val form = if (list.none { it.name == st.form.strategy } && list.isNotEmpty()) {
                        withStrategy(st.form, list.first())
                    } else {
                        st.form
                    }
                    st.copy(strategies = list, health = health, loadingStrategies = false, form = form)
                }
            } catch (e: TraderException) {
                _newRun.update { it.copy(loadingStrategies = false, connectError = e.message) }
            }
        }
    }

    fun editForm(change: (RunForm) -> RunForm) {
        _newRun.update { it.copy(form = change(it.form), problems = emptyList(), runError = null) }
    }

    fun pickStrategy(info: StrategyInfo) = editForm { withStrategy(it, info) }

    fun pickKind(kind: String) = editForm { form ->
        if (form.kind == kind) return@editForm form
        val info = _newRun.value.strategies.firstOrNull { it.name == form.strategy }
        val settings = info?.params?.associate { p ->
            val d = p.default.content
            p.name to if (kind == "walkforward") suggestGrid(d) else d
        } ?: form.settings
        form.copy(kind = kind, settings = settings)
    }

    fun startRun() {
        val st = _newRun.value
        if (st.running) return
        when (val r = st.form.toRequest()) {
            is RunForm.Result.Invalid -> _newRun.update { it.copy(problems = r.problems) }
            is RunForm.Result.Ok -> {
                _newRun.update { it.copy(running = true, problems = emptyList(), runError = null) }
                viewModelScope.launch {
                    try {
                        val run = withContext(Dispatchers.IO) { c.nexus().run(r.request) }
                        c.myRuns.add(run)
                        _newRun.update { it.copy(running = false) }
                        _finishedRun.value = run.id
                        _liveLog.update { it.copy(log = null) } // stale now
                    } catch (e: TraderException) {
                        _newRun.update { it.copy(running = false, runError = e.message) }
                    }
                }
            }
        }
    }

    fun finishedRunShown() {
        _finishedRun.value = null
    }

    fun loadLiveLog() {
        if (!nexus.value.configured || _liveLog.value.loading) return
        _liveLog.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            _liveLog.value = try {
                LiveLogState(log = withContext(Dispatchers.IO) { c.nexus().log() })
            } catch (e: TraderException) {
                LiveLogState(error = e.message)
            }
        }
    }

    companion object {
        fun withStrategy(form: RunForm, info: StrategyInfo): RunForm {
            val settings = info.params.associate { p ->
                val d = p.default.content
                p.name to if (form.kind == "walkforward") suggestGrid(d) else d
            }
            return form.copy(strategy = info.name, settings = settings)
        }

        /** A starting list of values around a default: 200 → "100, 150, 200, 250". */
        fun suggestGrid(default: String): String {
            val n = default.toDoubleOrNull() ?: return default
            if (n <= 0 || n != Math.floor(n)) return default
            val v = n.toLong()
            val step = maxOf(1L, v / 4)
            return listOf(v - 2 * step, v - step, v, v + step).filter { it > 0 }.distinct().joinToString(", ")
        }
    }
}
