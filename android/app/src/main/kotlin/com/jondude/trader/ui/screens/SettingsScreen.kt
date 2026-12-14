package com.jondude.trader.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.jondude.trader.core.Format
import com.jondude.trader.core.UpdateInfo
import com.jondude.trader.store.NexusSettings
import com.jondude.trader.ui.ConnectionTest
import com.jondude.trader.ui.components.Dot
import com.jondude.trader.ui.components.ErrorNote
import com.jondude.trader.ui.components.Muted
import com.jondude.trader.ui.components.Panel
import com.jondude.trader.ui.components.SectionTitle
import com.jondude.trader.ui.components.VSpace
import com.jondude.trader.ui.theme.Figures
import com.jondude.trader.ui.theme.Palette
import com.jondude.trader.update.UpdateState

@Composable
fun SettingsContent(
    nexus: NexusSettings,
    connection: ConnectionTest,
    update: UpdateState,
    versionName: String,
    onSaveNexus: (String, String) -> Unit,
    onUseAutomatic: () -> Unit,
    onTest: () -> Unit,
    onCheckUpdates: () -> Unit,
    onInstall: (UpdateInfo) -> Unit,
    modifier: Modifier = Modifier,
) {
    var address by rememberSaveable(nexus.address) { mutableStateOf(nexus.address) }
    var token by rememberSaveable(nexus.token) { mutableStateOf(nexus.token) }
    var advancedExpanded by rememberSaveable { mutableStateOf(false) }
    val dirty = address.trim() != nexus.address || token.trim() != nexus.token
    Column(
        modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .imePadding()
            .padding(horizontal = 16.dp)
            .padding(bottom = 32.dp),
    ) {
        SectionTitle("Nexus")
        Muted("The app finds the trader service on Nexus by itself — no address or token to type.")
        VSpace(6)
        when {
            nexus.hasOverride -> Muted("Using the custom address below instead of automatic discovery.")
            nexus.autoBaseUrl.isNotBlank() -> Muted("Last found at ${nexus.autoBaseUrl}.")
            else -> Muted("It checks Nexus over Tailscale first, then on your home network.")
        }
        VSpace(12)
        OutlinedButton(
            onClick = onTest,
            enabled = !dirty && connection !is ConnectionTest.Testing,
        ) { Text(if (connection is ConnectionTest.Testing) "Testing" else "Test connection") }
        VSpace(10)
        when (connection) {
            is ConnectionTest.Ok -> Row(verticalAlignment = Alignment.CenterVertically) {
                Dot(Palette.Sage)
                Spacer(Modifier.width(10.dp))
                Muted(
                    "Connected to trader ${connection.health.version}, prices from ${connection.health.source.replaceFirstChar { it.uppercase() }}.",
                    color = Palette.Sage,
                )
            }
            is ConnectionTest.Failed -> ErrorNote(connection.message)
            else -> Unit
        }
        VSpace(8)
        Panel {
            Text("Starting the service on Nexus", style = MaterialTheme.typography.titleSmall)
            VSpace(6)
            Muted(
                "On Nexus it runs as the trader systemd user service on port 8772, with no token. " +
                    "The app connects to it automatically.",
            )
            VSpace(6)
            Text(
                "systemctl --user enable --now trader",
                style = Figures.merge(MaterialTheme.typography.bodyMedium),
                color = Palette.Brass,
            )
        }
        VSpace(12)
        TextButton(onClick = { advancedExpanded = !advancedExpanded }) {
            Text(if (advancedExpanded) "Hide advanced" else "Advanced — custom service address")
        }
        if (advancedExpanded) {
            Muted("Only for a trader service running somewhere other than Nexus. Port 8770 is added if you leave it out.")
            VSpace(8)
            OutlinedTextField(
                value = address,
                onValueChange = { address = it },
                label = { Text("Address") },
                placeholder = { Text("nexus or 100.x.y.z") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = token,
                onValueChange = { token = it },
                label = { Text("Access token (optional)") },
                supportingText = { Text("Only if that service was started with TRADER_API_TOKEN.") },
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                modifier = Modifier.fillMaxWidth(),
            )
            VSpace(4)
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = { onSaveNexus(address, token) }, enabled = dirty) { Text("Save") }
                if (nexus.hasOverride) {
                    OutlinedButton(
                        onClick = {
                            address = ""
                            token = ""
                            onUseAutomatic()
                        },
                    ) { Text("Use automatic instead") }
                }
            }
        }

        SectionTitle("Updates")
        UpdatePanel(update, versionName, onCheckUpdates, onInstall)

        SectionTitle("About")
        Muted(
            "Trader-1 tests trading ideas on past prices before any money is involved. " +
                "The app never moves, deposits or invests money, and it has no live trading.",
        )
        VSpace(8)
        Muted(
            "A broker's practice account, with play money, comes in a later stage, and only once a strategy " +
                "beats buy-and-hold on unseen years at double costs.",
            color = Palette.Faint,
        )
    }
}

@Composable
private fun UpdatePanel(
    update: UpdateState,
    versionName: String,
    onCheck: () -> Unit,
    onInstall: (UpdateInfo) -> Unit,
) {
    Panel {
        Text("Version $versionName", style = Figures.merge(MaterialTheme.typography.titleSmall))
        VSpace(6)
        when (update) {
            UpdateState.Idle -> Muted("Updates arrive from GitHub on their own. You can also check now.")
            UpdateState.Checking -> Muted("Checking GitHub.")
            UpdateState.UpToDate -> Muted("This is the newest version.", color = Palette.Sage)
            is UpdateState.Available -> Muted("${update.info.tag} is ready to install.", color = Palette.Brass)
            is UpdateState.Downloading -> {
                Muted("Downloading ${update.info.tag}.")
                VSpace(8)
                val p = update.progress
                if (p == null) {
                    LinearProgressIndicator(Modifier.fillMaxWidth(), color = Palette.Brass)
                } else {
                    LinearProgressIndicator(progress = { p }, modifier = Modifier.fillMaxWidth(), color = Palette.Brass)
                }
            }
            is UpdateState.Ready -> Muted("${update.info.tag} is downloaded. Install it to finish.", color = Palette.Brass)
            is UpdateState.Failed -> ErrorNote(update.message)
        }
        VSpace(12)
        val info = when (update) {
            is UpdateState.Available -> update.info
            is UpdateState.Ready -> update.info
            is UpdateState.Failed -> update.info
            else -> null
        }
        if (info != null) {
            Button(onClick = { onInstall(info) }) {
                Text(if (info.sizeBytes > 0) "Install ${info.tag} (${mb(info.sizeBytes)})" else "Install ${info.tag}")
            }
        } else {
            OutlinedButton(
                onClick = onCheck,
                enabled = update !is UpdateState.Checking && update !is UpdateState.Downloading,
            ) { Text("Check for updates") }
        }
    }
}

private fun mb(bytes: Long) = Format.num(bytes / 1_048_576.0, 1) + " MB"
