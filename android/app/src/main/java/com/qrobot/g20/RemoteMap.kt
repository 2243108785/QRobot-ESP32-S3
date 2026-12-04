package com.qrobot.g20

import android.content.Context
import android.content.SharedPreferences
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * G20 遥控器实体摇杆 / 按键  →  机器人动作的映射与执行层。
 *
 * v1.21 改动（按用户要求）：
 *  1. 去掉「学习模式」，键位**写死**在 [FIXED_BINDINGS] 里，打开就能用；
 *  2. 所有输入事件都进 [InputProbe]：主界面悬浮条实时显示「按键码 / 轴值 / 设备名」，
 *     用来定位「按了没反应」到底是没进安卓、还是码不对、还是网络没通；
 *  3. 摇杆轴不再只读 AXIS_X/AXIS_Y，事件里出现的每一条轴都会打印（含 Z/RZ/HAT），
 *     这样即使 G20 把摇杆挂在非常规轴上也能一眼看出来。
 */
object RemoteMap {

    const val BASE_URL = "http://192.168.4.1"
    private const val PREFS = "qrobot_remote_map"

    /** 可以绑定按键的动作。摇杆是轴，不在此列。 */
    enum class KeyAction(val id: String, val label: String) {
        VIB_ON("vib_on", "R1 振动开"),
        VIB_OFF("vib_off", "R2 振动关"),
        PHOTO_HQ("photo_hq", "G-S 拨杆 → 高清拍照"),
        PHOTO_FAST("photo_fast", "G-S 拨杆 → 快速拍照"),
        PHOTO_MODE_TOGGLE("photo_mode", "G-S 拨杆（翻转切换）"),
        PHOTO("photo", "顶部左键 拍照"),
        VIDEO("video", "顶部右键 录像启停"),
        STOP("stop", "急停（全停 33）");

        companion object {
            fun byId(id: String): KeyAction? = values().firstOrNull { it.id == id }
        }
    }

    /** 一条按键绑定：keyCode + scanCode（scanCode=0 表示只比 keyCode）。 */
    data class Binding(val keyCode: Int, val scanCode: Int = 0) {
        fun matches(ev: KeyEvent): Boolean =
            ev.keyCode == keyCode && (scanCode == 0 || ev.scanCode == scanCode)

        fun label(): String {
            val name = KeyEvent.keyCodeToString(keyCode).removePrefix("KEYCODE_")
            return if (scanCode == 0) name else "$name/$scanCode"
        }
    }

    /**
     * 写死的键位表。
     *
     * 只放「主流安卓手柄 + 常见遥控器」的候选码；G20 到底报哪个码由悬浮条/诊断页现场确认，
     * 确认后把真实码补进来即可。同一动作允许多个候选码（任一命中就触发）。
     */
    val FIXED_BINDINGS: Map<KeyAction, List<Binding>> = mapOf(
        KeyAction.VIB_ON to listOf(
            Binding(KeyEvent.KEYCODE_BUTTON_R1),   // 103
            Binding(KeyEvent.KEYCODE_BUTTON_2)     // 189
        ),
        KeyAction.VIB_OFF to listOf(
            Binding(KeyEvent.KEYCODE_BUTTON_R2),   // 105
            Binding(KeyEvent.KEYCODE_BUTTON_1)     // 188
        ),
        KeyAction.PHOTO to listOf(
            Binding(KeyEvent.KEYCODE_CAMERA),      // 27
            Binding(KeyEvent.KEYCODE_BUTTON_X),    // 99
            Binding(KeyEvent.KEYCODE_BUTTON_L1)    // 102
        ),
        KeyAction.VIDEO to listOf(
            Binding(KeyEvent.KEYCODE_BUTTON_Y),    // 100
            Binding(KeyEvent.KEYCODE_BUTTON_START),// 108
            Binding(KeyEvent.KEYCODE_BUTTON_R1)    // 占位，真正码待确认时会打到日志
        ),
        KeyAction.PHOTO_MODE_TOGGLE to listOf(
            Binding(KeyEvent.KEYCODE_BUTTON_SELECT), // 109
            Binding(KeyEvent.KEYCODE_BUTTON_MODE)    // 110
        ),
        KeyAction.STOP to listOf(
            Binding(KeyEvent.KEYCODE_BUTTON_THUMBR), // 107
            Binding(KeyEvent.KEYCODE_BUTTON_THUMBL)  // 106
        )
    )

    // ---------------- 配置 ----------------

    var bindings: MutableMap<KeyAction, Binding> = mutableMapOf()
    var deadZone: Float = 0.28f
    var moveSpeed: Int = 150
    var vibratePower: Int = 255
    var invertY: Boolean = false
    var axisX: Int = MotionEvent.AXIS_X
    var axisY: Int = MotionEvent.AXIS_Y
    var hqPhotoMode: Boolean = false
    var settingsButtonVisible: Boolean = true

    /** 诊断页打开时置 true：只打印事件，不发指令，避免按键把机器人开走。 */
    @Volatile var probeOnly: Boolean = false

    private var prefs: SharedPreferences? = null
    private var listener: ((String) -> Unit)? = null

    private var currentDir: Int = 0
    private var lastMotionProbeMs: Long = 0
    private var lastMotionLogMs: Long = 0
    private val seenKeys = mutableSetOf<Int>()

    @Volatile var videoRecording: Boolean = false
        private set

    // ---------------- 生命周期 ----------------

    fun init(context: Context) {
        if (prefs != null) return
        val p = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        prefs = p
        load(p)
    }

    fun setListener(l: ((String) -> Unit)?) {
        listener = l
    }

    private fun log(msg: String) {
        InputProbe.add(msg)
        listener?.let { l ->
            Handler(Looper.getMainLooper()).post { l(msg) }
        }
    }

    private fun load(p: SharedPreferences) {
        applyDefaults()
        val raw = p.getString("config", null) ?: return
        try {
            val o = JSONObject(raw)
            deadZone = o.optDouble("deadzone", deadZone.toDouble()).toFloat()
            moveSpeed = o.optInt("speed", moveSpeed)
            vibratePower = o.optInt("vib", vibratePower)
            invertY = o.optBoolean("invertY", invertY)
            axisX = o.optInt("axisX", axisX)
            axisY = o.optInt("axisY", axisY)
            hqPhotoMode = o.optBoolean("hq", hqPhotoMode)
            settingsButtonVisible = o.optBoolean("gear", settingsButtonVisible)
        } catch (_: Exception) {
            // 配置损坏就用默认值
        }
    }

    fun applyDefaults() {
        bindings.clear()
        for ((action, list) in FIXED_BINDINGS) {
            list.firstOrNull()?.let { bindings[action] = it }
        }
    }

    fun save() {
        val p = prefs ?: return
        val o = JSONObject()
        o.put("deadzone", deadZone.toDouble())
        o.put("speed", moveSpeed)
        o.put("vib", vibratePower)
        o.put("invertY", invertY)
        o.put("axisX", axisX)
        o.put("axisY", axisY)
        o.put("hq", hqPhotoMode)
        o.put("gear", settingsButtonVisible)
        p.edit().putString("config", o.toString()).apply()
    }

    // ---------------- 事件入口 ----------------

    fun keyName(code: Int): String = KeyEvent.keyCodeToString(code).removePrefix("KEYCODE_")

    /** 把 MotionEvent 里所有出现过的轴都拼出来，摇杆挂在非常规轴上也能看见。 */
    fun axesSummary(ev: MotionEvent): String {
        val sb = StringBuilder()
        for (i in 0 until 32) {
            val v = ev.getAxisValue(i)
            if (v.isNaN()) continue
            if (kotlin.math.abs(v) < 0.001f) continue
            if (sb.isNotEmpty()) sb.append(' ')
            sb.append(axisName(i)).append('=').append("%.2f".format(v))
        }
        return if (sb.isEmpty()) "全中位" else sb.toString()
    }

    private fun axisName(axis: Int): String = when (axis) {
        MotionEvent.AXIS_X -> "X"
        MotionEvent.AXIS_Y -> "Y"
        MotionEvent.AXIS_Z -> "Z"
        MotionEvent.AXIS_RZ -> "RZ"
        MotionEvent.AXIS_RX -> "RX"
        MotionEvent.AXIS_RY -> "RY"
        MotionEvent.AXIS_HAT_X -> "HAT_X"
        MotionEvent.AXIS_HAT_Y -> "HAT_Y"
        MotionEvent.AXIS_LTRIGGER -> "LT"
        MotionEvent.AXIS_RTRIGGER -> "RT"
        MotionEvent.AXIS_THROTTLE -> "THR"
        MotionEvent.AXIS_RUDDER -> "RUD"
        MotionEvent.AXIS_WHEEL -> "WHEEL"
        else -> "A$axis"
    }

    fun sourceName(src: Int): String {
        val names = mutableListOf<String>()
        if (src and InputDevice.SOURCE_JOYSTICK != 0) names.add("JOYSTICK")
        if (src and InputDevice.SOURCE_GAMEPAD != 0) names.add("GAMEPAD")
        if (src and InputDevice.SOURCE_KEYBOARD != 0) names.add("KEYBOARD")
        if (src and InputDevice.SOURCE_DPAD != 0) names.add("DPAD")
        if (src and InputDevice.SOURCE_MOUSE != 0) names.add("MOUSE")
        if (src and InputDevice.SOURCE_TOUCHSCREEN != 0) names.add("TOUCH")
        return if (names.isEmpty()) "0x" + Integer.toHexString(src) else names.joinToString("|")
    }

    /**
     * @return true 表示本事件已被遥控映射消费，不再交给 WebView。
     */
    fun onKeyEvent(ev: KeyEvent): Boolean {
        if (ev.action != KeyEvent.ACTION_DOWN && ev.action != KeyEvent.ACTION_UP) return false

        val dev = ev.device
        val line = "[KEY] %s %s(%d) scan=%d rep=%d src=%s dev=%s".format(
            if (ev.action == KeyEvent.ACTION_DOWN) "↓" else "↑",
            keyName(ev.keyCode), ev.keyCode, ev.scanCode, ev.repeatCount,
            sourceName(ev.source), dev?.name ?: "?"
        )
        InputProbe.add(line)
        log(line)

        if (ev.action == KeyEvent.ACTION_UP) return false
        if (ev.repeatCount > 0) return true

        val action = bindings.entries.firstOrNull { it.value.matches(ev) }?.key
        if (action == null) {
            // 没绑上的键不要吞掉，交给系统（返回键/音量键还能用）
            if (seenKeys.add(ev.keyCode)) {
                InputProbe.add("[KEY] 未映射码 ${ev.keyCode} = ${keyName(ev.keyCode)}")
            }
            return false
        }
        if (probeOnly) {
            InputProbe.add("[KEY] 命中 ${action.label}（诊断模式，不发指令）")
            return true
        }
        perform(action)
        return true
    }

    fun onMotionEvent(ev: MotionEvent): Boolean {
        val src = ev.source
        val isStick = (src and InputDevice.SOURCE_JOYSTICK) != 0 ||
                (src and InputDevice.SOURCE_GAMEPAD) != 0

        // 任何来源的动事件都先记一笔，便于确认「到底有没有事件」
        val now = System.currentTimeMillis()
        if (isStick || now - lastMotionProbeMs > 500) {
            lastMotionProbeMs = now
            val line = "[AXIS] %s %s dev=%s".format(
                sourceName(src), axesSummary(ev), ev.device?.name ?: "?"
            )
            InputProbe.add(line)
            if (isStick && now - lastMotionLogMs > 500) {
                lastMotionLogMs = now
                log(line)
            }
        }
        if (!isStick) return false

        val x = ev.getAxisValue(axisX)
        val y = ev.getAxisValue(axisY)
        val mag = kotlin.math.max(kotlin.math.abs(x), kotlin.math.abs(y))
        if (mag < 0.05f && currentDir == 0) return false
        if (probeOnly) return true

        val yy = if (invertY) -y else y
        val exit = deadZone * 0.6f
        val dir = when {
            kotlin.math.abs(yy) >= kotlin.math.abs(x) ->
                when {
                    yy <= -deadZone -> 1
                    yy >= deadZone -> 2
                    kotlin.math.abs(yy) < exit && currentDir in 1..2 -> 0
                    else -> currentDir
                }
            else -> when {
                x <= -deadZone -> 3
                x >= deadZone -> 4
                kotlin.math.abs(x) < exit && currentDir in 3..4 -> 0
                else -> currentDir
            }
        }

        if (dir != currentDir) {
            currentDir = dir
            when (dir) {
                1 -> sendCmd("11", moveSpeed)
                2 -> sendCmd("22", moveSpeed)
                3 -> sendCmd("12", moveSpeed)
                4 -> sendCmd("21", moveSpeed)
                else -> sendCmd("00", 0)
            }
            InputProbe.add("[MOVE] dir=$dir speed=$moveSpeed")
        }
        return true
    }

    fun releaseAll() {
        if (currentDir != 0) {
            currentDir = 0
            sendCmd("00", 0)
        }
    }

    // ---------------- 动作执行 ----------------

    fun perform(action: KeyAction) {
        when (action) {
            KeyAction.VIB_ON -> {
                sendCmd("13", vibratePower)
                log("振动开（功率 $vibratePower）")
            }
            KeyAction.VIB_OFF -> {
                sendCmd("31", 0)
                log("振动关")
            }
            KeyAction.PHOTO_HQ -> {
                hqPhotoMode = true
                save()
                log("拍照模式：高清")
            }
            KeyAction.PHOTO_FAST -> {
                hqPhotoMode = false
                save()
                log("拍照模式：快速")
            }
            KeyAction.PHOTO_MODE_TOGGLE -> {
                hqPhotoMode = !hqPhotoMode
                save()
                log(if (hqPhotoMode) "拍照模式：高清" else "拍照模式：快速")
            }
            KeyAction.PHOTO -> {
                val url = if (hqPhotoMode) "$BASE_URL/photo?hq=1" else "$BASE_URL/photo"
                http("POST", url)
                log(if (hqPhotoMode) "拍照（高清）" else "拍照（快速）")
            }
            KeyAction.VIDEO -> toggleVideo()
            KeyAction.STOP -> {
                currentDir = 0
                sendCmd("33", 0)
                log("全停（33）")
            }
        }
    }

    private fun toggleVideo() {
        if (videoRecording) {
            http("GET", "$BASE_URL/video/stop")
            videoRecording = false
            log("停止录像")
        } else {
            http("GET", "$BASE_URL/video/start")
            videoRecording = true
            log("开始录像")
            Handler(Looper.getMainLooper()).postDelayed({ refreshVideoState() }, 1500)
        }
    }

    fun refreshVideoState() {
        http("GET", "$BASE_URL/video/status") { body ->
            val rec = body.contains("\"recording\":true")
            if (rec != videoRecording) {
                videoRecording = rec
                log(if (rec) "设备已在录像" else "设备已停止录像")
            }
            if (rec) {
                Handler(Looper.getMainLooper()).postDelayed({ refreshVideoState() }, 4000)
            }
        }
    }

    private fun sendCmd(cmd: String, value: Int) {
        val v = if (value <= 0) "" else value.toString()
        // 回执先记一笔：HUD / 诊断页能立刻看到指令确实发出去了
        log("→ /control?cmd=$cmd$v")
        http("GET", "$BASE_URL/control?cmd=$cmd$v")
    }

    // ---------------- HTTP ----------------

    private val worker: HandlerThread by lazy {
        HandlerThread("remote-http").apply { start() }
    }
    private val workerHandler: Handler by lazy { Handler(worker.looper) }

    @Volatile private var pendingJob: Runnable? = null

    fun http(method: String, url: String, onBody: ((String) -> Unit)? = null) {
        val job = Runnable {
            var conn: HttpURLConnection? = null
            try {
                conn = (URL(url).openConnection() as HttpURLConnection).apply {
                    requestMethod = method
                    connectTimeout = 1500
                    readTimeout = 2500
                    useCaches = false
                    setRequestProperty("Connection", "close")
                }
                if (method == "POST") {
                    conn.doOutput = true
                    conn.outputStream.use { it.write(ByteArray(0)) }
                }
                val code = conn.responseCode
                val body = try {
                    (if (code in 200..299) conn.inputStream else conn.errorStream)
                        ?.bufferedReader()?.use { it.readText() } ?: ""
                } catch (_: Exception) {
                    ""
                }
                if (code !in 200..299) {
                    log("HTTP $code  $url  →  ${body.take(60)}")
                }
                onBody?.invoke(body)
            } catch (e: Exception) {
                log("请求失败：${e.message}  ($url)")
            } finally {
                conn?.disconnect()
            }
        }
        pendingJob?.let { workerHandler.removeCallbacks(it) }
        pendingJob = job
        workerHandler.post(job)
    }
}
