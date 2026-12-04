package com.qrobot.g20

import android.app.Application

/**
 * 云卓 RCSDK 官方示例是在 Application.onCreate 里 initSDK 的。
 * 放到 Activity 里初始化可能拿不到遥控器连接回调，所以这里单独建一个 Application。
 */
class QRobotApp : Application() {
    override fun onCreate() {
        super.onCreate()
        try { RcStick.init(this) } catch (_: Throwable) {}
    }
}
