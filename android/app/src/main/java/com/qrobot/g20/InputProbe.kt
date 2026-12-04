package com.qrobot.g20

import android.os.Handler
import android.os.Looper

/**
 * 全局输入事件探针。
 *
 * 目的：G20 真机上「按键/摇杆到底有没有进安卓输入系统」这件事必须能被看见。
 * 主界面的悬浮条、诊断页、网页日志都从这里取同一份最近事件，
 * 这样用户按一下键，屏幕上立刻能看到是什么码、什么来源、轴值多少。
 */
object InputProbe {

    private const val MAX_LINES = 40

    private val lines = ArrayDeque<String>()
    private val listeners = mutableListOf<(List<String>) -> Unit>()

    fun add(line: String) {
        Handler(Looper.getMainLooper()).post {
            lines.addLast(line)
            while (lines.size > MAX_LINES) lines.removeFirst()
            val snapshot = lines.toList()
            listeners.toList().forEach { l -> runCatching { l(snapshot) } }
        }
    }

    fun snapshot(): List<String> = lines.toList()

    fun clear() {
        Handler(Looper.getMainLooper()).post {
            lines.clear()
            val empty = emptyList<String>()
            listeners.toList().forEach { l -> runCatching { l(empty) } }
        }
    }

    fun addListener(l: (List<String>) -> Unit) {
        listeners.add(l)
        l(snapshot())
    }

    fun removeListener(l: (List<String>) -> Unit) {
        listeners.remove(l)
    }
}
