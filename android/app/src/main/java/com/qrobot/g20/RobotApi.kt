package com.qrobot.g20

import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.util.concurrent.Executors

class RobotApi(
    private val baseUrl: String = "http://192.168.4.1"
) {
    data class Response(
        val code: Int,
        val body: String
    ) {
        val ok: Boolean get() = code in 200..299
        fun jsonOrNull(): JSONObject? = try { JSONObject(body) } catch (_: Exception) { null }
    }

    private val executor = Executors.newFixedThreadPool(4)
    private val main = Handler(Looper.getMainLooper())

    fun get(
        path: String,
        connectTimeoutMs: Int = 1800,
        readTimeoutMs: Int = 5000,
        callback: (Result<Response>) -> Unit
    ) {
        executor.execute {
            val result = runCatching {
                val url = URL(baseUrl + path)
                val conn = (url.openConnection() as HttpURLConnection).apply {
                    requestMethod = "GET"
                    connectTimeout = connectTimeoutMs
                    readTimeout = readTimeoutMs
                    useCaches = false
                    setRequestProperty("Connection", "close")
                }

                try {
                    val code = conn.responseCode
                    val stream = if (code in 200..399) conn.inputStream else conn.errorStream
                    val body = if (stream != null) {
                        BufferedReader(InputStreamReader(stream)).use { it.readText() }
                    } else {
                        ""
                    }
                    Response(code, body)
                } finally {
                    conn.disconnect()
                }
            }
            main.post { callback(result) }
        }
    }

    fun control(cmd: String, callback: (Result<Response>) -> Unit = {}) =
        get("/control?cmd=${enc(cmd)}", callback = callback)

    fun setSpeed(value: Int, callback: (Result<Response>) -> Unit = {}) =
        get("/speed?value=$value", callback = callback)

    fun setPower(value: Int, callback: (Result<Response>) -> Unit = {}) =
        get("/power?value=$value", callback = callback)

    fun cameraPower(state: String, callback: (Result<Response>) -> Unit) =
        get("/camera/power?state=${enc(state)}&ts=${System.currentTimeMillis()}",
            readTimeoutMs = 2500, callback = callback)

    fun cameraStatus(callback: (Result<Response>) -> Unit) =
        get("/camera/status?ts=${System.currentTimeMillis()}",
            readTimeoutMs = 1800, callback = callback)

    fun cameraConfig(query: String = "", callback: (Result<Response>) -> Unit) {
        val suffix = if (query.isBlank()) "" else "?$query"
        get("/camera/config$suffix", callback = callback)
    }

    fun focus(cmd: String, callback: (Result<Response>) -> Unit) =
        get("/camera/focus?cmd=${enc(cmd)}", readTimeoutMs = 3500, callback = callback)

    fun voltage(callback: (Result<Response>) -> Unit) =
        get("/voltage", callback = callback)

    fun logs(callback: (Result<Response>) -> Unit) =
        get("/logs?ts=${System.currentTimeMillis()}", callback = callback)

    fun clearLogs(callback: (Result<Response>) -> Unit) =
        get("/logs/clear?ts=${System.currentTimeMillis()}", callback = callback)

    fun sdStatus(callback: (Result<Response>) -> Unit) =
        get("/sd/status", callback = callback)

    fun photo(callback: (Result<Response>) -> Unit) =
        get("/photo", readTimeoutMs = 5000, callback = callback)

    fun videoConfig(callback: (Result<Response>) -> Unit) =
        get("/video/config", callback = callback)

    fun videoStart(fps: Int, seconds: Int, callback: (Result<Response>) -> Unit) =
        get("/video/start?fps=$fps&seconds=$seconds", readTimeoutMs = 5000, callback = callback)

    fun videoStop(callback: (Result<Response>) -> Unit) =
        get("/video/stop", readTimeoutMs = 5000, callback = callback)

    fun videoStatus(callback: (Result<Response>) -> Unit) =
        get("/video/status", callback = callback)

    private fun enc(value: String): String =
        URLEncoder.encode(value, Charsets.UTF_8.name())
}
