package com.qrobot.g20

import android.content.Context
import android.graphics.BitmapFactory
import android.util.AttributeSet
import androidx.appcompat.widget.AppCompatImageView
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class MjpegView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : AppCompatImageView(context, attrs) {

    private val running = AtomicBoolean(false)
    private var executor: ExecutorService? = null

    @Volatile
    private var connection: HttpURLConnection? = null

    @Volatile
    var onStreamError: ((String) -> Unit)? = null

    fun start(url: String) {
        stop()
        running.set(true)
        executor = Executors.newSingleThreadExecutor().also { pool ->
            pool.execute { readLoop(url) }
        }
    }

    fun stop() {
        running.set(false)
        try {
            connection?.disconnect()
        } catch (_: Exception) {
        }
        connection = null

        executor?.shutdownNow()
        executor = null
    }

    private fun readLoop(urlText: String) {
        while (running.get()) {
            var conn: HttpURLConnection? = null
            try {
                conn = (URL(urlText).openConnection() as HttpURLConnection).apply {
                    connectTimeout = 2500
                    readTimeout = 6000
                    useCaches = false
                    setRequestProperty("Connection", "close")
                }
                connection = conn

                val code = conn.responseCode
                if (code !in 200..299) {
                    throw IOException("MJPEG HTTP $code")
                }

                BufferedInputStream(conn.inputStream, 64 * 1024).use { input ->
                    while (running.get()) {
                        var line = readAsciiLine(input) ?: break

                        // 寻找 multipart boundary，例如 --frame
                        while (running.get() && !line.startsWith("--")) {
                            line = readAsciiLine(input) ?: break
                        }
                        if (!running.get()) break

                        var contentLength = -1

                        // 读取当前帧头
                        while (running.get()) {
                            val header = readAsciiLine(input) ?: break
                            if (header.isBlank()) break

                            val idx = header.indexOf(':')
                            if (idx > 0) {
                                val name = header.substring(0, idx).trim()
                                val value = header.substring(idx + 1).trim()
                                if (name.equals("Content-Length", ignoreCase = true)) {
                                    contentLength = value.toIntOrNull() ?: -1
                                }
                            }
                        }

                        if (contentLength <= 0 || contentLength > 4_500_000) {
                            // ESP32 当前输出带 Content-Length；若异常，重新建立连接。
                            throw IOException("Invalid Content-Length: $contentLength")
                        }

                        val jpeg = ByteArray(contentLength)
                        readFully(input, jpeg)

                        val options = BitmapFactory.Options().apply {
                            inPreferredConfig = android.graphics.Bitmap.Config.RGB_565
                        }
                        val bitmap = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, options)
                            ?: continue

                        post {
                            if (running.get()) {
                                setImageBitmap(bitmap)
                            } else {
                                bitmap.recycle()
                            }
                        }

                        // 消耗 JPEG 后面的 CRLF（若存在）
                        input.mark(2)
                        val b1 = input.read()
                        val b2 = input.read()
                        if (!(b1 == '\r'.code && b2 == '\n'.code)) {
                            input.reset()
                        }
                    }
                }
            } catch (e: Exception) {
                if (running.get()) {
                    post { onStreamError?.invoke(e.message ?: "视频流连接失败") }
                    try {
                        Thread.sleep(500)
                    } catch (_: InterruptedException) {
                        break
                    }
                }
            } finally {
                try {
                    conn?.disconnect()
                } catch (_: Exception) {
                }
                if (connection === conn) connection = null
            }
        }
    }

    private fun readAsciiLine(input: BufferedInputStream): String? {
        val out = ByteArrayOutputStream(128)
        while (running.get()) {
            val b = input.read()
            if (b < 0) return if (out.size() == 0) null else out.toString(Charsets.US_ASCII.name())
            if (b == '\n'.code) break
            if (b != '\r'.code) out.write(b)
            if (out.size() > 4096) throw IOException("MJPEG header line too long")
        }
        return out.toString(Charsets.US_ASCII.name())
    }

    private fun readFully(input: BufferedInputStream, buffer: ByteArray) {
        var offset = 0
        while (running.get() && offset < buffer.size) {
            val n = input.read(buffer, offset, buffer.size - offset)
            if (n < 0) throw IOException("Unexpected end of MJPEG stream")
            offset += n
        }
        if (offset != buffer.size) throw IOException("MJPEG frame interrupted")
    }

    override fun onDetachedFromWindow() {
        stop()
        super.onDetachedFromWindow()
    }
}
