package com.jondude.trader.core

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.IOException

@Serializable
internal data class GitHubRelease(
    @SerialName("tag_name") val tagName: String,
    val name: String? = null,
    val body: String? = null,
    val draft: Boolean = false,
    val prerelease: Boolean = false,
    val assets: List<GitHubAsset> = emptyList(),
)

@Serializable
internal data class GitHubAsset(
    val name: String,
    val size: Long = 0,
    @SerialName("browser_download_url") val url: String,
)

/** A newer build on the repo's latest GitHub Release. */
data class UpdateInfo(
    val versionCode: Int,
    val tag: String,
    val apkUrl: String,
    val apkName: String,
    val sizeBytes: Long,
    val notes: String,
)

/** Checks the public repo's latest release. No GitHub account needed. */
class UpdateChecker(
    private val http: HttpTransport,
    private val url: String = Feed.RELEASES_URL,
    private val json: Json = TraderJson,
) {
    /** The newer release, or null when the installed build is current. */
    fun check(installedVersionCode: Int): UpdateInfo? {
        val res = try {
            http.get(url, mapOf("Accept" to "application/vnd.github+json"))
        } catch (e: IOException) {
            throw TraderException("Couldn't reach GitHub to check for updates.", e)
        }
        if (res.code == 404) return null // no release published yet
        if (!res.ok) throw TraderException("GitHub answered with error ${res.code} while checking for updates.")
        return parse(res.body, installedVersionCode)
    }

    internal fun parse(body: String, installedVersionCode: Int): UpdateInfo? {
        val release = json.decodeFromString(GitHubRelease.serializer(), body)
        if (release.draft || release.prerelease) return null
        val code = versionCodeOf(release.tagName) ?: return null
        if (code <= installedVersionCode) return null
        val apk = release.assets.firstOrNull { it.name.endsWith(".apk", ignoreCase = true) } ?: return null
        return UpdateInfo(code, release.tagName, apk.url, apk.name, apk.size, release.body.orEmpty())
    }

    companion object {
        /** "v1.0.42" → 42: the trailing number is the CI run number and the versionCode. */
        fun versionCodeOf(tag: String): Int? = Regex("(\\d+)$").find(tag.trim())?.value?.toIntOrNull()
    }
}
