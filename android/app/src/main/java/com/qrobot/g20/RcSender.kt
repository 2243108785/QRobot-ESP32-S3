package com.qrobot.g20

import android.util.Log
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicReference

/**
 * 直接把遥控动作变成设备 HTTP 指令，不再经过网页 JS。
 *
 * 之前是 evaluateJavascript 调 window.onRcEvent，页面一变（或网页还是旧版）
 * 命令就静默丢了；改成 App 自己发 HTTP，页面只负责显示，控制链路不再依赖网页。
 */
object RcSender {

    private const val TAG = "RcSender"
    private const val BASE = "http://192.168.4.1"

    private val exec = Executors.newSingleThreadExecutor()

    @Volatile private var lastMove = ""

    /** 摇杆指令「只保留最新」：连续推杆时新位置直接覆盖旧的，绝不排队 */
    private val pendingMove = AtomicReference<String?>(null)
    @Volatile private var moveWorker: Thread? = null

    private fun httpGet(path: String): String? {
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL(BASE + path).openConnection() as HttpURLConnection).apply {
                connectTimeout = 1200
                readTimeout = 2500
                requestMethod = "GET"
                setRequestProperty("Connection", "keep-alive")
            }
            conn.inputStream.bufferedReader().use { it.readText() }
        } catch (t: Throwable) {
            Log.w(TAG, "GET $path 失败: " + t.message)
            null
        } finally {
            // 不 disconnect：连接回到 keep-alive 池，下次请求省掉三次握手
        }
    }

    private fun send(path: String) {
        exec.execute { httpGet(path) }
    }

    /** 连续量：只有方向或速度档变化才发，避免每 80ms 打一条请求 */
    private fun ensureMoveWorker() {
        if (moveWorker != null) return
        synchronized(this) {
            if (moveWorker != null) return
            moveWorker = Thread({
                while (true) {
                    val p = pendingMove.getAndSet(null)
                    if (p != null) httpGet(p) else try { Thread.sleep(4) } catch (_: InterruptedException) { }
                }
            }, "rc-move").apply { isDaemon = true; start() }
        }
    }

    fun move(cmd: String, speed: Int) {
        val q = (speed / 8) * 8          // 量化到 8，减少无意义抖动
        val key = "$cmd:$q"
        if (key == lastMove) return
        lastMove = key
        ensureMoveWorker()
        pendingMove.set("/control?cmd=$cmd$q")   // 覆盖式，不排队
    }

    fun stopMove() {
        if (lastMove == "00") return
        lastMove = "00"
        ensureMoveWorker()
        pendingMove.set("/control?cmd=00")
    }

    fun vibOn(power: Int) = send("/control?cmd=13$power")

    fun vibOff() = send("/control?cmd=31")

    fun estop() {
        lastMove = "00"
        ensureMoveWorker()
        pendingMove.set(null)
        pendingMove.set("/control?cmd=33")
    }

    /** L1：开关摄像头（先读 /cam 的当前状态再反转，避免状态不同步） */
    fun cameraToggle() {
        exec.execute {
            val st = httpGet("/cam")
            val on = st != null && st.contains("\"on\":true")
            httpGet("/camera/power?state=" + (if (on) "off" else "on"))
            Log.i(TAG, "cameraToggle: was on=$on")
        }
    }

    /** 拍照：高清/快速由当前模式决定 */
    fun photo(hq: Boolean) = send(if (hq) "/photo?hq=1" else "/photo")

    /** 录像：先读状态再决定 start / stop，避免状态不同步时按了没反应 */
    fun videoToggle() {
        exec.execute {
            val st = httpGet("/video/status")
            val recording = st != null && st.contains("\"recording\":true")
            httpGet(if (recording) "/video/stop" else "/video/start")
            Log.i(TAG, "videoToggle: recording=$recording")
        }
    }
}
