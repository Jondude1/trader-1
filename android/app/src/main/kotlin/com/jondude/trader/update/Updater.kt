package com.jondude.trader.update

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.core.content.FileProvider
import com.jondude.trader.core.TraderException
import com.jondude.trader.core.UpdateChecker
import com.jondude.trader.core.UpdateInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI

sealed interface UpdateState {
    data object Idle : UpdateState
    data object Checking : UpdateState
    data object UpToDate : UpdateState
    data class Available(val info: UpdateInfo, val dismissed: Boolean = false) : UpdateState
    data class Downloading(val info: UpdateInfo, val progress: Float?) : UpdateState
    data class Ready(val info: UpdateInfo, val file: File) : UpdateState
    data class Failed(val message: String, val info: UpdateInfo? = null) : UpdateState
}

/**
 * Keeps the app current from the repo's GitHub Releases, so Jon never has to
 * open GitHub: check, download the APK, then hand it to Android's installer.
 */
class Updater(
    private val context: Context,
    private val checker: UpdateChecker,
    private val installedVersionCode: Int,
    private val lastCheck: () -> Long,
    private val setLastCheck: (Long) -> Unit,
) {
    private val _state = MutableStateFlow<UpdateState>(UpdateState.Idle)
    val state: StateFlow<UpdateState> = _state.asStateFlow()

    private val dir: File get() = File(context.cacheDir, "updates")

    /** Quiet check when the app comes to the front, at most every 30 minutes. */
    suspend fun checkQuietly(now: Long = System.currentTimeMillis()) {
        if (now - lastCheck() < QUIET_INTERVAL_MS) return
        when (_state.value) {
            is UpdateState.Downloading, is UpdateState.Ready, is UpdateState.Available -> return
            else -> check(quiet = true)
        }
    }

    suspend fun check(quiet: Boolean = false) = withContext(Dispatchers.IO) {
        if (_state.value is UpdateState.Downloading) return@withContext
        if (!quiet) _state.value = UpdateState.Checking
        try {
            val info = checker.check(installedVersionCode)
            setLastCheck(System.currentTimeMillis())
            _state.value = if (info == null) UpdateState.UpToDate else UpdateState.Available(info)
            if (info == null) cleanUp()
        } catch (e: TraderException) {
            _state.value = if (quiet) UpdateState.Idle else UpdateState.Failed(e.message ?: "Update check failed.")
        }
    }

    fun later() {
        val s = _state.value
        if (s is UpdateState.Available) _state.value = s.copy(dismissed = true)
    }

    /** Download the APK, then open the installer (or the permission screen it needs first). */
    suspend fun downloadAndInstall(info: UpdateInfo) {
        val ready = _state.value
        val file = if (ready is UpdateState.Ready && ready.info == info && ready.file.exists()) {
            ready.file
        } else {
            download(info) ?: return
        }
        install(file)
    }

    private suspend fun download(info: UpdateInfo): File? = withContext(Dispatchers.IO) {
        _state.value = UpdateState.Downloading(info, null)
        try {
            dir.mkdirs()
            val safeName = info.apkName.replace(Regex("[^A-Za-z0-9._-]"), "_").ifEmpty { "update.apk" }
            val target = File(dir, safeName)
            val partial = File(dir, "$safeName.part")
            fetch(info.apkUrl, partial) { done, total ->
                val p = if (total > 0) (done.toFloat() / total).coerceIn(0f, 1f) else null
                _state.value = UpdateState.Downloading(info, p)
            }
            if (target.exists()) target.delete()
            if (!partial.renameTo(target)) throw IOException("couldn't save the download")
            _state.value = UpdateState.Ready(info, target)
            target
        } catch (e: IOException) {
            _state.value = UpdateState.Failed("The download didn't finish. Try again.", info)
            null
        }
    }

    /**
     * GitHub answers a release download with a redirect to its file host on
     * another domain, which HttpURLConnection won't follow by itself.
     */
    private fun fetch(url: String, out: File, progress: (Long, Long) -> Unit) {
        var current = url
        repeat(MAX_REDIRECTS) {
            val conn = URI(current).toURL().openConnection() as HttpURLConnection
            try {
                conn.instanceFollowRedirects = false
                conn.connectTimeout = 15_000
                conn.readTimeout = 60_000
                conn.setRequestProperty("User-Agent", "trader-1-android")
                conn.setRequestProperty("Accept", "application/octet-stream")
                val code = conn.responseCode
                if (code in 300..399) {
                    val next = conn.getHeaderField("Location") ?: throw IOException("redirect without a target")
                    current = URI(current).resolve(next).toString()
                    if (!current.startsWith("https://")) throw IOException("refusing a non-https download")
                    return@repeat
                }
                if (code !in 200..299) throw IOException("download answered $code")
                val total = conn.contentLengthLong
                conn.inputStream.use { input ->
                    out.outputStream().use { output ->
                        val buf = ByteArray(64 * 1024)
                        var done = 0L
                        var lastReport = 0L
                        while (true) {
                            val n = input.read(buf)
                            if (n < 0) break
                            output.write(buf, 0, n)
                            done += n
                            if (done - lastReport > 256 * 1024) {
                                progress(done, total)
                                lastReport = done
                            }
                        }
                        progress(done, total)
                    }
                }
                return
            } finally {
                conn.disconnect()
            }
        }
        throw IOException("too many redirects")
    }

    private fun install(file: File) {
        val pm = context.packageManager
        if (!pm.canRequestPackageInstalls()) {
            // Android asks once per app: "Allow from this source". After that, tap Update again.
            val intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(intent)
            return
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.updates", file)
        val intent = Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            context.startActivity(intent)
        } catch (e: ActivityNotFoundException) {
            val s = _state.value
            _state.value = UpdateState.Failed("This phone has no installer that opens APK files.", (s as? UpdateState.Ready)?.info)
        }
    }

    private fun cleanUp() {
        dir.listFiles()?.forEach { it.delete() }
    }

    private companion object {
        const val QUIET_INTERVAL_MS = 30 * 60 * 1000L
        const val MAX_REDIRECTS = 5
    }
}
