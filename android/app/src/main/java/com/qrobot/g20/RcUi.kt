package com.qrobot.g20

/**
 * 遥控动作 -> 页面 UI 的桥：RcStick 调用 sync()，MainActivity 把请求转成
 * evaluateJavascript("onRcUi(...)")，页面据此高亮按钮 / 跟随滑块。
 */
object RcUi {

    @Volatile
    private var sink: ((String, String) -> Unit)? = null

    fun setSink(f: ((String, String) -> Unit)?) {
        sink = f
    }

    fun sync(action: String, value: String) {
        try {
            sink?.invoke(action, value)
        } catch (_: Throwable) {
        }
    }
}
