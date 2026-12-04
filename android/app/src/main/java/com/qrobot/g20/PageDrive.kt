package com.qrobot.g20

import android.os.SystemClock
import android.webkit.WebView
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/**
 * 把遥控动作「翻译成页面上的一次真实操作」：
 *   move     -> 同步速度滑块，方向和速度作为一条指令发送（松手发停止）。
 *   vib-*    -> 拖振动滑块 / 点振动开 / 点振动关
 *   photo 等 -> 点对应按钮
 * 其他离散动作沿用页面按钮的处理函数。
 */
object PageDrive {

    @Volatile private var webView: WebView? = null
    @Volatile private var uiPost: ((Runnable) -> Unit)? = null

    private const val MOVE_MAX_AGE_MS = 300L
    private data class Move(val script: String, val expiresAt: Long)
    private data class MotionBatch(
        val emergencyStop: Boolean = false,
        val neutral: Boolean = false,
        val move: Move? = null,
    )
    private val pendingMotion = AtomicReference<MotionBatch?>(null)
    private val pendingVibration = AtomicReference<String?>(null)
    private val pumpScheduled = AtomicBoolean(false)

    /** 页面 JS 是否已经就绪（onPageFinished 置真）；没就绪时发的 drive 会丢，所以要先记下来 */
    @Volatile private var ready = false
    private var pendingGear = ""

    fun setReady(v: Boolean) {
        ready = v
        if (!v) {
            pendingMotion.set(null)
            pendingVibration.set(null)
        }
        if (v && pendingGear.isNotEmpty()) {
            val g = pendingGear
            pendingGear = ""
            drive("photo-mode", g)
        }
    }

    fun isReady(): Boolean = ready

    fun attach(wv: WebView, post: (Runnable) -> Unit) {
        webView = wv
        uiPost = post
    }

    fun drive(action: String, value: String) {
        // 开机时页面还没加载完：photo-mode（G-S 档位）先存着，等页面就绪再补发
        if (!ready && action == "photo-mode") {
            pendingGear = value
            return
        }
        if (action == "estop") {
            pendingMotion.set(MotionBatch(emergencyStop = true))
            scheduleLatest()
            return
        }
        val js = "if(window.rcDrive)rcDrive(" + q(action) + "," + q(value) + ");"
        runOnUi(js)
    }

    /** 运动和振动各自保留最新值，松杆停止不会被振动更新覆盖。 */
    fun driveLatest(action: String, value: String) {
        val script = "rcDrive(" + q(action) + "," + q(value) + ");"
        if (action == "move") {
            var queued: MotionBatch?
            var next: MotionBatch
            val move = Move(script, SystemClock.elapsedRealtime() + MOVE_MAX_AGE_MS)
            do {
                queued = pendingMotion.get()
                val batch = queued ?: MotionBatch()
                next = if (value == "00:0") batch.copy(neutral = true, move = null) else batch.copy(move = move)
            } while (!pendingMotion.compareAndSet(queued, next))
        } else {
            pendingVibration.set(script)
        }
        scheduleLatest()
    }

    private fun scheduleLatest() {
        if (!pumpScheduled.compareAndSet(false, true)) return
        post {
            try {
                val batch = pendingMotion.getAndSet(null)
                val motion = buildString {
                    if (batch?.emergencyStop == true) append("rcDrive(\"estop\",\"\");")
                    if (batch?.neutral == true) append("rcDrive(\"move\",\"00:0\");")
                    val move = batch?.move
                    if (move != null) {
                        val remaining = move.expiresAt - SystemClock.elapsedRealtime()
                        if (remaining > 0) append("if(Date.now() <= ${System.currentTimeMillis() + remaining}){${move.script}}")
                    }
                }
                val vibration = pendingVibration.getAndSet(null).orEmpty()
                if (motion.isNotEmpty() || vibration.isNotEmpty()) {
                    webViewRef()?.evaluateJavascript("if(window.rcDrive){$motion$vibration}", null)
                }
            } finally {
                pumpScheduled.set(false)
                if (pendingMotion.get() != null || pendingVibration.get() != null) scheduleLatest()
            }
        }
    }

    private fun webViewRef(): WebView? = webView

    private fun runOnUi(js: String) = post { webViewRef()?.evaluateJavascript(js, null) }

    private fun post(r: Runnable) {
        val f = uiPost
        if (f != null) f(r) else r.run()
    }

    private fun q(s: String): String {
        val b = StringBuilder("\"")
        for (c in s) {
            when (c) {
                '\\' -> b.append("\\\\")
                '"' -> b.append("\\\"")
                '\n' -> b.append("\\n")
                '\r' -> b.append("\\r")
                else -> b.append(c)
            }
        }
        return b.append('"').toString()
    }
}
