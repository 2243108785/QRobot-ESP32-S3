package com.qrobot.g20

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.util.TypedValue
import android.view.Gravity
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity

/**
 * 输入诊断页（v1.21）：不再有「学习」，只回答三个问题 ——
 *   1. 系统里到底有没有摇杆/按键设备？
 *   2. 每个设备上报哪些轴、范围多少？
 *   3. 现在按下按键 / 推动摇杆，安卓收到了什么码？
 *
 * 打开方式：APP 左上角 ⚙，或 adb shell am start -n com.qrobot.g20/.RemoteMapActivity
 */
class RemoteMapActivity : AppCompatActivity() {

    private lateinit var eventView: TextView
    private lateinit var deviceView: TextView

    /** 固定引用，onPause 才能正确摘掉（匿名 lambda 每次都是新对象）。 */
    private val probeListener: (List<String>) -> Unit = { lines ->
        runOnUiThread { renderEvents(lines) }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        RemoteMap.init(this)
        setContentView(buildUi())
        deviceView.text = describeDevices()
    }

    override fun onResume() {
        super.onResume()
        // 诊断期间只记录、不发指令，避免误把机器人开走
        RemoteMap.probeOnly = true
        RemoteMap.setListener { msg -> appendEvent(msg) }
        InputProbe.addListener(probeListener)
        renderEvents(InputProbe.snapshot())
    }

    override fun onPause() {
        super.onPause()
        RemoteMap.probeOnly = false
        RemoteMap.setListener(null)
        InputProbe.removeListener(probeListener)
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        RemoteMap.onKeyEvent(event)
        return super.dispatchKeyEvent(event)
    }

    override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
        RemoteMap.onMotionEvent(event)
        return super.dispatchGenericMotionEvent(event)
    }

    // ---------------- 日志渲染 ----------------

    private val events = ArrayDeque<String>()

    private fun appendEvent(msg: String) {
        runOnUiThread {
            events.addLast(msg)
            while (events.size > 30) events.removeFirst()
            eventView.text = events.joinToString("\n")
        }
    }

    private fun renderEvents(lines: List<String>) {
        if (lines.isEmpty()) return
        eventView.text = lines.takeLast(30).joinToString("\n")
    }

    /** 列出系统输入设备 + 每个设备的摇杆轴范围（关键证据）。 */
    private fun describeDevices(): String {
        val sb = StringBuilder()
        val ids = InputDevice.getDeviceIds()
        sb.append("系统输入设备 ${ids.size} 个\n")
        for (id in ids) {
            val d = InputDevice.getDevice(id) ?: continue
            if (d.isVirtual) continue
            sb.append("\n#").append(id).append(' ').append(d.name)
            sb.append("\n   sources=0x").append(Integer.toHexString(d.sources))
            sb.append(" (").append(RemoteMap.sourceName(d.sources)).append(')')
            sb.append("\n   vendor=").append(d.vendorId).append(" product=").append(d.productId)
            val ranges = d.motionRanges
            if (ranges != null && ranges.isNotEmpty()) {
                for (r in ranges) {
                    if (r.axis == MotionEvent.AXIS_X || r.axis == MotionEvent.AXIS_Y ||
                        r.axis == MotionEvent.AXIS_Z || r.axis == MotionEvent.AXIS_RZ ||
                        r.axis == MotionEvent.AXIS_HAT_X || r.axis == MotionEvent.AXIS_HAT_Y
                    ) {
                        sb.append("\n   axis=").append(r.axis)
                            .append(" min=").append(r.min)
                            .append(" max=").append(r.max)
                            .append(" flat=").append(r.flat)
                    }
                }
            }
            sb.append('\n')
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            sb.append("\n提示：若这里只有触摸屏/按键灯等设备，说明 G20 的摇杆根本没接进安卓输入系统。")
        }
        return sb.toString()
    }

    // ---------------- UI ----------------

    private fun buildUi(): ViewGroup {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#101418"))
            setPadding(dp(10), dp(8), dp(10), dp(8))
        }

        root.addView(TextView(this).apply {
            text = "输入诊断（按键 / 摇杆）"
            setTextColor(Color.WHITE)
            textSize = 16f
            setTypeface(typeface, Typeface.BOLD)
        })

        root.addView(TextView(this).apply {
            text = "下面会实时显示安卓收到的事件。若按遥控器时这里没有任何新行，说明事件没进 APP。"
            setTextColor(Color.parseColor("#9FB3C8"))
            textSize = 11f
            setPadding(0, dp(2), 0, dp(6))
        })

        val btnRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.START
        }
        btnRow.addView(smallButton("清空") {
            events.clear()
            eventView.text = ""
            InputProbe.clear()
        })
        btnRow.addView(smallButton("复制") {
            val text = buildString {
                append(deviceView.text).append("\n\n--- 事件 ---\n").append(eventView.text)
            }
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("qrobot-input", text))
            appendEvent("已复制到剪贴板（可粘贴到聊天里发给我）")
        })
        btnRow.addView(smallButton("返回") { finish() })
        root.addView(btnRow)

        // 设备清单
        val devScroll = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 0.42f
            )
        }
        deviceView = TextView(this).apply {
            setTextColor(Color.parseColor("#B7E1CD"))
            textSize = 10f
            typeface = Typeface.MONOSPACE
            setTextIsSelectable(true)
        }
        devScroll.addView(deviceView)
        root.addView(devScroll)

        // 实时事件
        val evScroll = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 0.58f
            )
            setPadding(0, dp(6), 0, 0)
        }
        eventView = TextView(this).apply {
            setTextColor(Color.parseColor("#FFD479"))
            textSize = 10f
            typeface = Typeface.MONOSPACE
            setTextIsSelectable(true)
            text = "(等待事件…)"
        }
        evScroll.addView(eventView)
        root.addView(evScroll)

        return root
    }

    private fun smallButton(text: String, onClick: () -> Unit): Button =
        Button(this).apply {
            this.text = text
            textSize = 12f
            setOnClickListener { onClick() }
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, 0, dp(6), dp(4)) }
        }

    private fun dp(v: Int): Int = TypedValue.applyDimension(
        TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics
    ).toInt()
}
