package com.jondude.trader.core

import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URI

/** A response with its body already read, so callers never leak a connection. */
class HttpResponse(val code: Int, val body: String, val headers: Map<String, String> = emptyMap()) {
    val ok: Boolean get() = code in 200..299
}

/** The little HTTP the app needs. Swappable so tests can fake a server. */
interface HttpTransport {
    @Throws(IOException::class)
    fun get(url: String, headers: Map<String, String> = emptyMap(), readTimeoutMs: Int = 20_000): HttpResponse

    @Throws(IOException::class)
    fun post(
        url: String,
        json: String,
        headers: Map<String, String> = emptyMap(),
        readTimeoutMs: Int = 20_000,
    ): HttpResponse
}

/** Plain `HttpURLConnection`: works the same on Android and on a desktop JVM. */
class UrlConnectionTransport(
    private val userAgent: String = "trader-1-android",
    private val connectTimeoutMs: Int = 10_000,
    private val maxBytes: Int = 8 * 1024 * 1024,
) : HttpTransport {
    override fun get(url: String, headers: Map<String, String>, readTimeoutMs: Int): HttpResponse =
        request("GET", url, null, headers, readTimeoutMs)

    override fun post(
        url: String,
        json: String,
        headers: Map<String, String>,
        readTimeoutMs: Int,
    ): HttpResponse = request("POST", url, json, headers, readTimeoutMs)

    private fun request(
        method: String,
        url: String,
        json: String?,
        headers: Map<String, String>,
        readTimeoutMs: Int,
    ): HttpResponse {
        val conn = URI(url).toURL().openConnection() as HttpURLConnection
        try {
            conn.requestMethod = method
            conn.connectTimeout = connectTimeoutMs
            conn.readTimeout = readTimeoutMs
            conn.instanceFollowRedirects = true
            conn.setRequestProperty("User-Agent", userAgent)
            conn.setRequestProperty("Accept", "application/json")
            headers.forEach { (k, v) -> conn.setRequestProperty(k, v) }
            if (json != null) {
                val bytes = json.toByteArray(Charsets.UTF_8)
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.setFixedLengthStreamingMode(bytes.size)
                conn.outputStream.use { it.write(bytes) }
            }
            val code = conn.responseCode
            val stream: InputStream? = if (code in 200..399) conn.inputStream else conn.errorStream
            val body = stream?.use { readLimited(it) } ?: ""
            val out = conn.headerFields.entries
                .filter { it.key != null && it.value.isNotEmpty() }
                .associate { it.key.lowercase() to it.value.first() }
            return HttpResponse(code, body, out)
        } finally {
            conn.disconnect()
        }
    }

    // InputStream.readNBytes is Android 13+, so read by hand.
    private fun readLimited(input: InputStream): String {
        val out = java.io.ByteArrayOutputStream()
        val buf = ByteArray(16 * 1024)
        while (true) {
            val n = input.read(buf)
            if (n < 0) break
            out.write(buf, 0, n)
            if (out.size() > maxBytes) {
                throw IOException("response larger than ${maxBytes / 1024 / 1024} MB")
            }
        }
        return out.toString("UTF-8")
    }
}
