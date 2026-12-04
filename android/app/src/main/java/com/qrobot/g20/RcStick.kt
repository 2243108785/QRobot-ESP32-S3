package com.qrobot.g20

import android.content.Context
import android.os.SystemClock
import android.util.Log
import com.skydroid.rcsdk.KeyManager
import com.skydroid.rcsdk.RCSDKManager
import com.skydroid.rcsdk.SDKManagerCallBack
import com.skydroid.rcsdk.common.callback.CompletionCallbackWith
import com.skydroid.rcsdk.common.error.SkyException
import com.skydroid.rcsdk.key.RemoteControllerKey
import java.util.concurrent.CopyOnWriteArrayList

/**
 * 云卓 G20 遥控 → QRobot 指令。
 *
 * 依据官方 ControllerSDK（G30controller 仓库里的 YzG20ConnectUtils.bindData）：
 *   量程 1050..1950，中位 1500；按键按下时对应通道 = 1950。
 *   ch[3]=左摇杆X  ch[2]=左摇杆Y  ch[0]=右X  ch[1]=右Y  ch[12]=软急停
 *   ch[10]=L1  ch[6]=L2  ch[14]=R1  ch[15]=R2  ch[5]=HOME  ch[7]=CAMERA
 *   ch[11]=PUMP  ch[12]=STOP
 *
 * 映射表（用户确认）：
 *   左摇杆 Y → 前进/后退（连续量，速度随杆量）
 *   左摇杆 X → 左转/右转（连续量）
 *   摇杆回中 → 停止（自动发 00）
 *   R1 → 振动开，R2 → 振动关（单次触发）
 *   顶端左（CAMERA）→ 拍照
 *   顶端右（PUMP）→ 开始/结束录像（状态切换）
 *   G-S 拨杆 → 高清/快速拍照模式
 */
object RcStick {

    private const val TAG = "RcStick"
    private const val CENTER = 1500
    private const val HALF = 450
    private const val DEAD = 0.12f
    private const val POLL_MS = 60L
    private const val MOVE_REFRESH_MS = 300L

    /** 左摇杆 Y：真机向上推是数值变小？这里统一翻转开关，方向不对只改这一行 */
    private const val INVERT_Y = true

    /** 振动默认功率 */
    private const val VIB_POWER = 220

    private val listeners = CopyOnWriteArrayList<(String) -> Unit>()

    @Volatile private var initialized = false
    @Volatile private var running = false
    @Volatile private var connected = false
    @Volatile private var lastDataMs = 0L
    @Volatile private var deviceType = "unknown"
    @Volatile private var pollThread: Thread? = null
    @Volatile private var pollGeneration = 0
    private var appCtx: Context? = null

    @Volatile var channelCount = 0
        private set

    fun isInitialized(): Boolean = initialized
    fun isConnected(): Boolean = connected
    fun deviceName(): String = deviceType

    private val ch = IntArray(16) { CENTER }
    private val prevCh = IntArray(16) { CENTER }
    private var lastLine = ""
    private var beat = 0
    private var getFail = 0
    private var getFailLogged = 0
    private var lastGear = ""
    private var lastSentMove = ""
    private var lastMoveSentMs = 0L
    private var lastSampleRequestMs = 0L
    private var movementRequiresNeutral = true
    private var lastSentVib = -1
    private var lastVibNotch = 0

    // 未占用通道（4/8/9/13）：按下后持续 >900ms 判为锁存拨杆（G-S），
    // 短促一下即回中（<450ms）判为旋钮。不再依赖开机采样，随时可用。
    private val freeChans = intArrayOf(8, 9, 13, 4, 5)
    private var latchChan = -1
    private var latchSign = 0
    // v1.67 的判定方式（用户确认旋钮手感正确）：开机采样 2.5 秒，
    // 某一路长时间偏在一边 → 判为锁存拨杆（G-S）；其余通道按旋钮处理，上升沿换一档。
    private val awayTicks = IntArray(16)        // 开机采样期：各路偏出中心的次数
    private val knobLastMs = LongArray(16)      // 旋钮防抖：同一路 250ms 内只发一次
    private val knobPrevAway = BooleanArray(16) // 旋钮：上一拍是否偏出中心（判上升沿）
    private val holdStart = LongArray(16)       // 连续偏出中心的起始时刻（判锁存拨杆）
    // ===== 一次性「遥控识别」：把 三档开关(G-S) 与 波轮(旋钮) 分到两个通道上 =====
    // 实测（用户回报）：G-S = 通道 5 → 下标 4；右侧旋钮 = 通道 14 → 下标 13
    private var chanGear = 4                    // G-S 通道（0-based）
    private var chanKnob = 13                   // 旋钮通道（0-based）
    private var learnStep = 0                   // 0=不学 1=等 G-S 2=等旋钮
    private var learnStartMs = 0L
    private var learnPrompted = false
    private val startedMs = System.currentTimeMillis()
    private var sampleEndMs = 0L                // 开机采样截止时刻
    // 振动强度：由右摇杆上下连续调节，R1 开 / R2 关
    private var vibPower = 180
    private var lastVibLogMs = 0L

    fun setListener(l: (String) -> Unit) { listeners.add(l) }
    fun removeListener(l: (String) -> Unit) { listeners.remove(l) }

    private fun dumpUsb(ctx: Context?, tag: String) {
        try {
            val c = ctx ?: return
            val um = c.getSystemService(Context.USB_SERVICE) as android.hardware.usb.UsbManager
            val list = um.deviceList.values
            if (list.isEmpty()) { emit("[RC] USB 设备($tag)：无 —— 遥控模块没枚举出来") ; return }
            var i = 0
            for (d in list) {
                i++
                emit("[RC] USB 设备($tag)#" + i + " vid=0x" + Integer.toHexString(d.vendorId) +
                    " pid=0x" + Integer.toHexString(d.productId) + " cls=" + d.deviceClass)
            }
        } catch (t: Throwable) {
            emit("[RC] USB 枚举异常: " + t.message)
        }
    }

    private fun emit(msg: String) {
        // 按用户要求：App 不往网页日志写任何自己的行，只留在 logcat 供排查
        Log.d(TAG, msg)
    }

    @Synchronized
    private fun driveMovement(value: String) {
        if (!running || !connected) return
        if (movementRequiresNeutral) {
            if (value != "00:0") return
            movementRequiresNeutral = false
            // 页面也需要收一次真实回中，才能解除急停后的移动锁定。
            lastSentMove = ""
        }
        val now = SystemClock.elapsedRealtime()
        if (value == lastSentMove && (value == "00:0" || now - lastMoveSentMs < MOVE_REFRESH_MS)) return
        lastSentMove = value
        lastMoveSentMs = now
        PageDrive.driveLatest("move", value)
    }

    @Synchronized
    private fun stopMovement(emergency: Boolean = false) {
        movementRequiresNeutral = true
        lastSentMove = "00:0"
        if (emergency) PageDrive.drive("estop", "")
        else PageDrive.driveLatest("move", "00:0")
    }

    @Synchronized
    private fun acceptChannels(value: IntArray?, generation: Int, requestedMs: Long) {
        val now = SystemClock.elapsedRealtime()
        if (!running || generation != pollGeneration || now - requestedMs > MOVE_REFRESH_MS ||
            requestedMs <= lastSampleRequestMs || value == null || value.size < ch.size) return
        if (value[2] !in 800..2200 || value[3] !in 800..2200) return

        lastSampleRequestMs = requestedMs
        lastDataMs = now
        channelCount = value.size
        System.arraycopy(ch, 0, prevCh, 0, ch.size)
        System.arraycopy(value, 0, ch, 0, ch.size)
        if (!connected) {
            connected = true
            emit("[RC] 收到通道数据")
        }
        decode()
    }

    fun init(context: Context) {
        if (initialized) return
        appCtx = context.applicationContext
        // 通道号已实测写死（G-S=通道5、旋钮=通道14），不再读历史识别结果，避免被旧数据覆盖
        try {
            try { RCSDKManager.setDebug(true); RCSDKManager.setLogEnable(true) } catch (_: Throwable) {}
            dumpUsb(context, "启动时")
            RCSDKManager.initSDK(context.applicationContext, object : SDKManagerCallBack {
                override fun onRcConnected() {
                    connected = true
                    try { deviceType = RCSDKManager.getDeviceType()?.name ?: "null" } catch (_: Throwable) {}
                    emit("[RC] 遥控器已连接，型号=$deviceType")
                    applyDefaultSettings()
                }
                override fun onRcConnectFail(e: SkyException?) {
                    connected = false
                    emit("[RC] 遥控器连接失败: ${e?.message}")
                }
                override fun onRcDisconnect() {
                    connected = false
                    emit("[RC] 遥控器已断开")
                    stopMovement()
                }
            })
            initialized = true
            var dt0 = "null"
            try { dt0 = RCSDKManager.getDeviceType()?.name ?: "null" } catch (t: Throwable) { dt0 = "异常:" + t.message }
            emit("[RC] SDK 初始化完成，deviceType=" + dt0 + "，尝试主动连接…")
            try {
                RCSDKManager.connectToRC()
                emit("[RC] connectToRC() 已调用")
            } catch (t: Throwable) {
                emit("[RC] connectToRC 异常: " + t.message)
            }
        } catch (e: Throwable) {
            emit("[RC] SDK 初始化异常: ${e.message}")
        }
    }

    private fun applyDefaultSettings() {
        try {
            val lock = com.skydroid.rcsdk.common.remotecontroller.ButtonLockMode().apply {
                key1 = false; key2 = false; key3 = false; key4 = false
                key5 = false; key6 = false; key7 = false; key8 = false
            }
            KeyManager.set(RemoteControllerKey.KeyButtonLockMode, lock) { err ->
                if (err != null) emit("[RC] 按键自锁配置失败: ${err.message}")
                val mode = com.skydroid.rcsdk.common.remotecontroller.ControlMode.USA
                KeyManager.set(RemoteControllerKey.KeyControlMode, mode) { e2 ->
                    if (e2 != null) emit("[RC] 摇杆模式配置失败: ${e2.message}")
                    val cs = buildChannelSettings()
                    KeyManager.set(RemoteControllerKey.KeyChannelSettings, cs) { e3 ->
                        if (e3 != null) emit("[RC] 通道配置失败: ${e3.message}")
                        else emit("[RC] 通道配置已下发")
                    }
                }
            }
        } catch (e: Throwable) {
            emit("[RC] 下发默认配置异常: ${e.message}")
        }
    }

    private fun buildChannelSettings(): com.skydroid.rcsdk.common.remotecontroller.ChannelSettings {
        val cs = com.skydroid.rcsdk.common.remotecontroller.ChannelSettings()
        val map = intArrayOf(3, 4, 2, 1, 5, 12, 8, 13, 15, 16, 7, 14, 11, 6, 9, 10)
        for (i in 0 until 16) {
            val item = com.skydroid.rcsdk.common.remotecontroller.ChannelItem()
            item.index = i + 1
            item.mapping = map[i]
            item.max = 1950
            item.middle = 1500
            item.min = 1050
            item.reverse = false
            cs.channels[i] = item
        }
        return cs
    }

    fun start(context: Context) {
        init(context)
        if (running) return
        val generation = ++pollGeneration
        running = true
        val t = Thread({
            while (running && generation == pollGeneration) {
                try {
                    val requestedMs = SystemClock.elapsedRealtime()
                    KeyManager.get(RemoteControllerKey.KeyChannels,
                        object : CompletionCallbackWith<IntArray> {
                            override fun onSuccess(value: IntArray?) {
                                acceptChannels(value, generation, requestedMs)
                            }
                            override fun onFailure(e: SkyException) {
                                if (!running || generation != pollGeneration) return
                                getFail++
                                if (getFailLogged < 3) {
                                    getFailLogged++
                                    emit("[RC] 读取通道失败: " + (e.message ?: ""))
                                }
                            }
                        })
                } catch (_: Throwable) {
                }
                try { Thread.sleep(POLL_MS) } catch (_: InterruptedException) { }
                if (!running || generation != pollGeneration) break
                beat++
                if (!connected && beat % 38 == 0) {
                    var dt = "null"
                    try { dt = RCSDKManager.getDeviceType()?.name ?: "null" } catch (t: Throwable) { dt = "异常" }
                    deviceType = dt
                    try {
                        RCSDKManager.connectToRC()
                        emit("[RC] 重试连接 deviceType=" + dt)
                    } catch (t: Throwable) {
                        emit("[RC] connectToRC 异常: " + t.message + " deviceType=" + dt)
                    }
                    if (beat % 114 == 0) runCatching { dumpUsb(appCtx, "周期") }
                }
                if (connected && lastDataMs > 0 && SystemClock.elapsedRealtime() - lastDataMs > 2000) {
                    connected = false
                    emit("[RC] 2 秒没读到通道，判定断开")
                    stopMovement()
                }
                if (beat % 12 == 0) {
                    emit("[RC] raw=" + ch.joinToString(","))
                }
                if (beat % 37 == 0) {
                    emit("[RC] 心跳 连接=" + (if (connected) "是" else "否") +
                        " 型号=" + deviceType + " 通道=" + channelCount +
                        " 取值失败=" + getFail + " 原值1..4=" + ch[0] + "," + ch[1] + "," + ch[2] + "," + ch[3])
                }
            }
        }, "rc-stick")
        t.isDaemon = true
        t.start()
        pollThread = t
    }

    @Synchronized
    fun stop() {
        running = false
        pollGeneration++
        pollThread?.interrupt()
        pollThread = null
        stopMovement()
    }

    private fun norm(raw: Int): Float {
        val dz = (DEAD * HALF).toInt()
        val off = raw - CENTER
        if (Math.abs(off) <= dz) return 0f
        val v = (Math.abs(off) - dz).toFloat() / (HALF - dz).toFloat()
        val s = if (off > 0) v else -v
        return if (s > 1f) 1f else if (s < -1f) -1f else s
    }

    private val lastEdgeMs = LongArray(16)

    private fun pressed(i: Int): Boolean {
        if (ch[i] != 1950 || prevCh[i] == 1950) return false
        val now = System.currentTimeMillis()
        if (now - lastEdgeMs[i] < 400) return false   // 按键去抖：400ms 内重复的上升沿直接丢弃
        lastEdgeMs[i] = now
        return true
    }

    /**
     * G-S（锁存拨杆）与旋钮（瞬时）共用 4 个空闲通道，靠「按住时长」区分：
     *  - 偏出中心后持续 >= 900ms  -> 认定是 G-S，切高清/快速（只认这一路，之后翻转立刻响应）
     *  - 偏出中心后又回中且 < 450ms -> 认定是旋钮，转一档换分辨率
     */
    private fun saveMap() {
        try {
            val sp = appCtx?.getSharedPreferences("rcmap", Context.MODE_PRIVATE) ?: return
            sp.edit().putInt("gear", chanGear).putInt("knob", chanKnob).apply()
        } catch (_: Throwable) {}
    }

    private fun handleFreeChannels(now: Long) {
        if (sampleEndMs == 0L) sampleEndMs = now + 2500
        val sampling = now < sampleEndMs

        for (i in freeChans) {
            val v = ch[i]
            val valid = v in 400..2600
            val away = valid && Math.abs(v - CENTER) >= 400
            val sign = if (valid && v > CENTER) 1 else -1
            val rising = away && !knobPrevAway[i]

            if (away) {
                if (holdStart[i] == 0L) holdStart[i] = now
                awayTicks[i]++
            } else {
                holdStart[i] = 0L
            }

            // ---- 一次性识别：先拨 G-S，再转旋钮 ----
            if (learnStep > 0) {
                if (rising) {
                    if (learnStep == 1) {
                        chanGear = i
                        learnStep = 2
                        learnStartMs = now
                        PageDrive.drive("alert", "已记录 G-S = 通道" + (i + 1) + "\n请再转一下右侧旋钮")
                        knobPrevAway[i] = away
                        continue
                    } else if (learnStep == 2 && i != chanGear) {
                        chanKnob = i
                        learnStep = 0
                        saveMap()
                        PageDrive.drive("alert", "识别完成：G-S = 通道" + (chanGear + 1) + "，旋钮 = 通道" + (chanKnob + 1))
                        emit("[遥控] 已识别 G-S=ch" + (chanGear + 1) + " 旋钮=ch" + (chanKnob + 1))
                        knobPrevAway[i] = away
                        continue
                    }
                }
                if (now - learnStartMs > 45000) {
                    learnStep = 0
                    PageDrive.drive("alert", "识别超时：先按默认方式工作，G-S 可能仍与旋钮重复")
                }
                knobPrevAway[i] = away
                continue
            }

            val isGear = (chanGear >= 0 && i == chanGear) || i == latchChan
            val isKnob = if (chanKnob >= 0) (i == chanKnob) else (i != latchChan)

            if (isGear) {
                // G-S 是三档开关：中间 = 快速，两侧（上/下）都是 高清
                if (away) driveGear(-1) else driveGear(1)
            } else if (isKnob && rising && now - knobLastMs[i] >= 250) {
                if (!(sampling && awayTicks[i] > 10)) {
                    knobLastMs[i] = now
                    val up = v < CENTER
                    PageDrive.drive("res", if (up) "up" else "down")
                    emit("[遥控] 旋钮 " + (if (up) "up" else "down") + " (ch" + (i + 1) + ")")
                }
            }
            knobPrevAway[i] = away
        }

        // 没识别过、也没确认锁存通道时，才用开机采样自动猜（识别成功后不再猜）
        if (latchChan < 0 && chanGear < 0) {
            var best = -1
            var bestTicks = 0
            for (i in freeChans) {
                if (awayTicks[i] > bestTicks) { bestTicks = awayTicks[i]; best = i }
            }
            val held = best >= 0 && holdStart[best] != 0L && now - holdStart[best] >= 3000
            if (best >= 0 && (bestTicks >= 20 || held)) {
                latchChan = best
                latchSign = if (ch[best] > CENTER) 1 else -1
                emit("[遥控] G-S 通道=" + (best + 1))
                driveGear(latchSign)
            }
        }
    }

    private var gearWanted = ""

    /**
     * 当前档位："hq"（高清）/ "fast"（快速），未知返回 ""。
     * 页面开机时通过 Android.getGear() 主动来问，避免「先发指令、页面还没就绪」而丢档位。
     */
    fun currentGear(): String {
        if (gearWanted.isNotEmpty()) return gearWanted
        if (chanGear < 0) return ""
        val v = ch[chanGear]
        if (v < 400 || v > 2600) return ""
        return if (Math.abs(v - CENTER) >= 350) "hq" else "fast"
    }
    private var lastGearSendMs = 0L

    private fun driveGear(sign: Int) {
        val gear = if (sign > 0) "fast" else "hq"
        gearWanted = gear
        if (gear != lastGear) {
            lastGear = gear
            lastGearSendMs = System.currentTimeMillis()
            PageDrive.drive("photo-mode", gear)
            emit("[遥控] G-S -> " + gear)
        }
    }

    /**
     * 每 2 秒把「当前档位」推一次给页面：
     *   - 页面加载完得比遥控数据慢，开机那一次很容易丢；
     *   - 页面被刷新 / 重建后也需要重新对齐。
     * rcDrive 本身是幂等的（比对 localStorage 后才决定要不要点按钮），所以反复推不会乱。
     */
    private fun resendGear() {
        val now = System.currentTimeMillis()
        if (now - lastGearSendMs < 2000) return
        val g = currentGear()
        if (g.isEmpty()) return
        lastGearSendMs = now
        PageDrive.drive("photo-mode", g)
    }

    private var diagLastMs = 0L
    private fun diagFreeChannels(now: Long) {
        if (now - diagLastMs < 250) return
        val sb = StringBuilder()
        for (i in freeChans) {
            val v = ch[i]
            if (v < 400 || v > 2600) continue
            if (Math.abs(v - CENTER) < 500) continue
            sb.append(" ch").append(i + 1).append('=').append(v)
        }
        if (sb.isEmpty()) return
        diagLastMs = now
        emit("[遥控诊断]" + sb)
    }

    private fun vibStep(delta: Int) {
        val before = vibPower
        vibPower = (vibPower + delta).coerceIn(0, 255)
        if (vibPower == before) return
        lastSentVib = vibPower
        PageDrive.drive("vib-power", vibPower.toString())
        emit("[RC] 振动强度 " + vibPower)
    }

    private fun decode() {
        if (!connected) return
        if (ch[12] == 1950) {
            if (prevCh[12] != 1950) {
                stopMovement(emergency = true)
                emit("[RC] 急停")
            }
            return
        }
        // 实测校正：左右（ch3）保持原号，上下（ch2）取负
        var lx = norm(ch[3])
        var ly = -norm(ch[2])
        if (INVERT_Y) ly = -ly

        // 移动变化立即发送。持续运动时只用新通道样本低频续租。
        val mag = Math.max(Math.abs(ly), Math.abs(lx))
        if (mag < 0.05f) {
            driveMovement("00:0")
        } else {
            val cmd: String
            val amt: Float
            if (Math.abs(ly) >= Math.abs(lx)) {
                cmd = if (ly > 0) "11" else "22"
                amt = Math.abs(ly)
            } else {
                cmd = if (lx > 0) "21" else "12"
                amt = Math.abs(lx)
            }
            // 速度与推杆行程线性对应：杆量 0 -> 0，杆量满 -> 255（不再从 90 起步）
            val rawSpeed = (amt * 255f).toInt().coerceIn(0, 255)
            // 8 档量化只为防抖；推到头就发 255，避免「满杆只有 248」
            val speed = if (rawSpeed >= 248) 255 else (rawSpeed / 8) * 8
            driveMovement(cmd + ":" + speed)
        }

        // ---- 右摇杆左右：一格 ±1（精确调档，带回差防抖）----
        val rx = norm(ch[0])
        if (rx > 0.45f) {
            if (lastVibNotch != 1) { lastVibNotch = 1; vibStep(+1) }
        } else if (rx < -0.45f) {
            if (lastVibNotch != -1) { lastVibNotch = -1; vibStep(-1) }
        } else if (Math.abs(rx) < 0.30f) {
            lastVibNotch = 0
        }

        // ---- 右摇杆上下：连续微调（作为粗调补充），松手保持 ----
        val ry = -norm(ch[1])
        if (Math.abs(ry) > 0.15f) {
            val step = (ry * 12f).toInt()
            if (step != 0) {
                val before = vibPower
                vibPower = (vibPower + step).coerceIn(0, 255)
                if (vibPower != before && (vibPower == 0 || vibPower == 255 || Math.abs(vibPower - lastSentVib) >= 4)) {
                    lastSentVib = vibPower
                    PageDrive.driveLatest("vib-power", vibPower.toString())
                }
            }
        }

        // ---- 按键（上升沿单次触发）----
        if (pressed(14)) { PageDrive.drive("vib-on", vibPower.toString()); emit("[RC] 振动开") }
        if (pressed(15)) { PageDrive.drive("vib-off", ""); emit("[RC] 振动关") }
        if (pressed(7)) { PageDrive.drive("photo", ""); emit("[RC] 拍照") }
        if (pressed(11)) { PageDrive.drive("video", ""); emit("[RC] 录像") }
        if (pressed(10)) { PageDrive.drive("camera-toggle", ""); emit("[RC] 摄像头") }
        if (pressed(6)) { PageDrive.drive("pause-toggle", ""); emit("[RC] 画面暂停") }

        // ---- G-S（锁存拨杆）与旋钮（瞬间）----
        val nowMs = System.currentTimeMillis()
        if (!learnPrompted && chanGear < 0 && System.currentTimeMillis() - startedMs > 12000) {
            learnPrompted = true
            learnStep = 1
            learnStartMs = System.currentTimeMillis()
            PageDrive.drive("alert", "遥控识别（一次性）：请拨一下 G-S 开关")
        }
        handleFreeChannels(nowMs)
        resendGear()
        diagFreeChannels(nowMs)

        // 调试用的逐帧日志已去掉：日志区只留「连接/动作」两类关键信息
    }

    private fun moveText(lx: Float, ly: Float): String = when {
        Math.abs(ly) < 0.12f && Math.abs(lx) < 0.12f -> "停"
        Math.abs(ly) >= Math.abs(lx) -> if (ly > 0) "前进" else "后退"
        else -> if (lx > 0) "右转" else "左转"
    }

    fun channelsLine(): String {
        val sb = StringBuilder("[RC] 通道")
        for (i in 0 until 16) sb.append(' ').append(i + 1).append('=').append(ch[i])
        return sb.toString()
    }
}
