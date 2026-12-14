package com.jondude.trader

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import com.jondude.trader.core.UpdateInfo
import com.jondude.trader.ui.MainViewModel
import com.jondude.trader.ui.components.EquityIcon
import com.jondude.trader.ui.components.Muted
import com.jondude.trader.ui.components.PaperIcon
import com.jondude.trader.ui.screens.LabBookContent
import com.jondude.trader.ui.screens.LogContent
import com.jondude.trader.ui.screens.NewRunContent
import com.jondude.trader.ui.screens.PaperContent
import com.jondude.trader.ui.screens.ResultsContent
import com.jondude.trader.ui.screens.RunDetailContent
import com.jondude.trader.ui.screens.SettingsContent
import com.jondude.trader.ui.theme.Palette
import com.jondude.trader.ui.theme.TraderTheme
import com.jondude.trader.update.UpdateState

class MainActivity : ComponentActivity() {
    private val vm: MainViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { TraderTheme { TraderNav(vm) } }
    }
}

private enum class Tab(val route: String, val label: String, val title: String) {
    Paper("paper", "Paper", "Paper account"),
    Results("results", "Results", "Trader-1"),
    NewRun("new", "New run", "New run"),
    Log("log", "Log", "Research log"),
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TraderNav(vm: MainViewModel) {
    val nav = rememberNavController()
    val entry by nav.currentBackStackEntryAsState()
    val route = entry?.destination?.route
    val tab = Tab.entries.firstOrNull { it.route == route }
    val update by vm.update.collectAsStateWithLifecycle()
    val finished by vm.finishedRun.collectAsStateWithLifecycle()

    LifecycleResumeEffect(Unit) {
        vm.onResume()
        onPauseOrDispose { }
    }
    LaunchedEffect(finished) {
        finished?.let {
            vm.finishedRunShown()
            nav.navigate("run/$it")
        }
    }

    Scaffold(
        containerColor = Palette.Ink,
        topBar = {
            Column {
                TopAppBar(
                    title = {
                        Text(
                            tab?.title ?: if (route == "settings") "Settings" else "",
                            style = MaterialTheme.typography.titleLarge,
                        )
                    },
                    navigationIcon = {
                        if (tab == null) {
                            IconButton(onClick = { nav.popBackStack() }) {
                                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                            }
                        }
                    },
                    actions = {
                        if (tab != null) {
                            IconButton(onClick = { nav.navigate("settings") }) {
                                Icon(Icons.Filled.Settings, contentDescription = "Settings")
                            }
                        }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = Palette.Ink),
                )
                UpdateBanner(update, onInstall = vm::installUpdate, onLater = vm::updateLater)
            }
        },
        bottomBar = {
            if (tab != null) {
                NavigationBar(containerColor = Palette.Surface) {
                    Tab.entries.forEach { t ->
                        NavigationBarItem(
                            selected = t == tab,
                            onClick = { nav.goToTab(t.route) },
                            icon = { Icon(t.icon(), contentDescription = null) },
                            label = { Text(t.label) },
                            colors = NavigationBarItemDefaults.colors(
                                selectedIconColor = Palette.Brass,
                                selectedTextColor = Palette.Brass,
                                indicatorColor = Palette.Brass.copy(alpha = 0.16f),
                                unselectedIconColor = Palette.Muted,
                                unselectedTextColor = Palette.Muted,
                            ),
                        )
                    }
                }
            }
        },
    ) { padding ->
        NavHost(nav, startDestination = Tab.Paper.route, modifier = Modifier.padding(padding)) {
            composable(Tab.Paper.route) {
                val paper by vm.paper.collectAsStateWithLifecycle()
                LaunchedEffect(Unit) { vm.loadPaper() }
                PaperContent(
                    state = paper,
                    onRefresh = vm::refreshPaper,
                    onDeposit = vm::deposit,
                    onActNow = vm::actNow,
                    onOpenLab = { nav.navigate("lab/$it") },
                )
            }
            composable("lab/{name}") { back ->
                val name = back.arguments?.getString("name").orEmpty()
                val lab by vm.lab.collectAsStateWithLifecycle()
                LaunchedEffect(name) { vm.openLabBook(name) }
                LabBookContent(state = lab, onRefresh = vm::refreshLabBook)
            }
            composable(Tab.Results.route) {
                val results by vm.results.collectAsStateWithLifecycle()
                val mine by vm.myRuns.collectAsStateWithLifecycle()
                ResultsContent(results, mine, onOpen = { nav.navigate("run/$it") }, onRefresh = vm::refreshResults)
            }
            composable(Tab.NewRun.route) {
                val state by vm.newRun.collectAsStateWithLifecycle()
                val nexus by vm.nexus.collectAsStateWithLifecycle()
                val results by vm.results.collectAsStateWithLifecycle()
                LaunchedEffect(nexus) { vm.loadStrategies() }
                NewRunContent(
                    state = state,
                    nexusConfigured = nexus.configured,
                    fallbackSplits = results.bundle?.splits,
                    onOpenSettings = { nav.navigate("settings") },
                    onRetry = { vm.loadStrategies(force = true) },
                    onKind = vm::pickKind,
                    onStrategy = vm::pickStrategy,
                    onEdit = vm::editForm,
                    onRun = vm::startRun,
                )
            }
            composable(Tab.Log.route) {
                val results by vm.results.collectAsStateWithLifecycle()
                val live by vm.liveLog.collectAsStateWithLifecycle()
                val nexus by vm.nexus.collectAsStateWithLifecycle()
                LogContent(
                    published = results.bundle?.log,
                    publishedAt = results.bundle?.generatedAt,
                    live = live,
                    nexusConfigured = nexus.configured,
                    onRefreshLive = vm::loadLiveLog,
                )
            }
            composable("run/{id}") { back ->
                val id = back.arguments?.getString("id").orEmpty()
                // Re-read when either list changes so a refresh can't leave a stale page.
                vm.results.collectAsStateWithLifecycle().value
                val mine by vm.myRuns.collectAsStateWithLifecycle()
                val run = vm.findRun(id)
                if (run == null) {
                    Muted("This run isn't on the phone any more.", Modifier.padding(24.dp))
                } else {
                    RunDetailContent(
                        run = run,
                        mine = mine.any { it.id == id },
                        onForget = {
                            vm.forgetRun(id)
                            nav.popBackStack()
                        },
                    )
                }
            }
            composable("settings") {
                val nexus by vm.nexus.collectAsStateWithLifecycle()
                val connection by vm.connection.collectAsStateWithLifecycle()
                SettingsContent(
                    nexus = nexus,
                    connection = connection,
                    update = update,
                    versionName = BuildConfig.VERSION_NAME,
                    onSaveNexus = vm::saveNexus,
                    onUseAutomatic = vm::useAutomatic,
                    onTest = vm::testConnection,
                    onCheckUpdates = vm::checkForUpdates,
                    onInstall = vm::installUpdate,
                )
            }
        }
    }
}

private fun Tab.icon(): ImageVector = when (this) {
    Tab.Paper -> PaperIcon
    Tab.Results -> EquityIcon
    Tab.NewRun -> Icons.Filled.PlayArrow
    Tab.Log -> Icons.AutoMirrored.Filled.List
}

private fun NavHostController.goToTab(route: String) {
    navigate(route) {
        popUpTo(graph.findStartDestination().id) { saveState = true }
        launchSingleTop = true
        restoreState = true
    }
}

/** "Version 1.0.N is ready" across the top until it's installed or put off. */
@Composable
fun UpdateBanner(update: UpdateState, onInstall: (UpdateInfo) -> Unit, onLater: () -> Unit) {
    val (info, text) = when (update) {
        is UpdateState.Available -> if (update.dismissed) return else update.info to "${update.info.tag} is ready to install."
        is UpdateState.Downloading -> update.info to "Downloading ${update.info.tag}" +
            (update.progress?.let { " (${(it * 100).toInt()}%)" } ?: "") + "."
        is UpdateState.Ready -> update.info to "${update.info.tag} is downloaded."
        else -> return
    }
    Row(
        Modifier
            .fillMaxWidth()
            .background(Palette.Brass.copy(alpha = 0.14f))
            .padding(start = 16.dp, end = 8.dp, top = 4.dp, bottom = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, color = Palette.Text)
        if (update !is UpdateState.Downloading) {
            if (update is UpdateState.Available) TextButton(onClick = onLater) { Text("Later", color = Palette.Muted) }
            TextButton(onClick = { onInstall(info) }) { Text("Update", color = Palette.Brass) }
        }
    }
}

