package com.qrobot.g20

import android.annotation.SuppressLint
import android.app.DownloadManager
import android.app.ProgressDialog
import android.content.ClipData
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.MediaStore
import android.provider.Settings
import android.view.Gravity
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.zip.ZipInputStream

class MainActivity : AppCompatActivity() {

    private var aviProgressDialog: ProgressDialog? = null

    companion object {
        private const val ESP_BASE_URL = "http://192.168.4.1/"
        private const val ESP_DOWNLOAD_BASE_URL = "http://192.168.4.1:82/"
    }

    private lateinit var webView: WebView
    private val ioExecutor = Executors.newSingleThreadExecutor()
    private val mediaZipDownloadActive = AtomicBoolean(false)

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        RemoteMap.init(this)

        webView = findViewById(R.id.webView)

        // G20 真机每次启动都重新读取 APK 内的最新页面。
        webView.clearCache(true)
        webView.clearHistory()

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            cacheMode = WebSettings.LOAD_NO_CACHE
            mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            allowContentAccess = true
            allowFileAccess = true
            loadsImagesAutomatically = true
            mediaPlaybackRequiresUserGesture = false
            builtInZoomControls = false
            displayZoomControls = false
            useWideViewPort = true
            loadWithOverviewMode = false
        }

        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true)

        webView.addJavascriptInterface(AndroidBridge(), "Android")
        webView.webChromeClient = WebChromeClient()
        webView.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                PageDrive.setReady(true)
            }
        }

        // 仍保留普通下载能力；AVI 和 ZIP 在网页里会优先走 AndroidBridge。
        webView.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            downloadFile(url, userAgent, contentDisposition, mimeType)
        }

        val html = assets.open("index_app.html")
            .bufferedReader(Charsets.UTF_8)
            .use { it.readText() }

        webView.loadDataWithBaseURL(
            ESP_BASE_URL,
            html,
            "text/html",
            "UTF-8",
            null
        )

        // 遥控/摇杆这套调试 UI 暂时关闭：G20 的按键摇杆数据不进安卓输入系统，
        // 页面上的 ⚙ 按钮和顶部 HUD 只会干扰正常使用（代码保留，需要时再打开）。
        // addRemoteSettingsButton()
        // addInputHud()
        // logInputDevices()   // v1.68：不再往网页日志里打输入设备清单
    }

    /**
     * 输入事件 HUD（v1.21）：右上角一块半透明小面板，实时显示最近 3 条输入事件。
     * 点一下直接进「输入诊断」页，看设备清单与完整事件流。
     *
     * 存在的意义：现场排查「按键没反应」时，不需要连电脑也能一眼看到
     * 安卓到底有没有收到事件、收到的是什么码。
     */
    private fun addInputHud() {
        val container = findViewById<ViewGroup>(android.R.id.content) ?: return
        val hud = TextView(this).apply {
            text = "输入调试：等待事件…"
            textSize = 9f
            setTextColor(Color.parseColor("#9CFF9C"))
            setBackgroundColor(Color.parseColor("#B3000000"))
            setPadding(10, 6, 10, 6)
            typeface = android.graphics.Typeface.MONOSPACE
            setOnClickListener {
                startActivity(Intent(this@MainActivity, RemoteMapActivity::class.java))
            }
        }
        val lp = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            setMargins(0, 4, 0, 0)
        }
        container.addView(hud, lp)

        InputProbe.addListener { lines ->
            runOnUiThread {
                hud.text = if (lines.isEmpty()) {
                    "输入调试：等待事件…"
                } else {
                    lines.takeLast(3).joinToString("\n")
                }
            }
        }
    }

    /** 把系统里的输入设备打到网页日志里，方便确认 G20 到底上报了哪种摇杆/按键设备。 */
    private fun logInputDevices() {
        val ids = android.view.InputDevice.getDeviceIds()
        val sb = StringBuilder("[INPUT] 输入设备 ${ids.size} 个：")
        for (id in ids) {
            val d = android.view.InputDevice.getDevice(id) ?: continue
            if (d.isVirtual) continue
            sb.append("\n  #").append(id)
                .append(" ").append(d.name)
                .append("  sources=0x").append(Integer.toHexString(d.sources))
            if (d.supportsSource(android.view.InputDevice.SOURCE_JOYSTICK)) {
                sb.append(" [JOYSTICK]")
            }
        }
        val msg = sb.toString()
        webView.postDelayed({
            webView.evaluateJavascript(
                "if (typeof log === 'function') { log(${org.json.JSONObject.quote(msg)}); }",
                null
            )
        }, 2500)
    }

    // ---------------- G20 实体摇杆 / 按键 ----------------

    /**
     * 左上角小齿轮：进入「遥控器映射」设置页（学习键位、调死区/速度）。
     * 在设置页里可以关掉这个按钮。
     */
    private fun addRemoteSettingsButton() {
        if (!RemoteMap.settingsButtonVisible) return
        val container = findViewById<ViewGroup>(android.R.id.content) ?: return
        val gear = TextView(this).apply {
            text = "⚙"
            textSize = 16f
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.parseColor("#994F8792"))
            setPadding(20, 10, 20, 10)
            setOnClickListener {
                startActivity(Intent(this@MainActivity, RemoteMapActivity::class.java))
            }
        }
        val lp = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            setMargins(6, 6, 0, 0)
        }
        container.addView(gear, lp)
    }

    /** 实体按键交给 RemoteMap；不被映射消费的键继续走系统（返回键等）。 */
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (RemoteMap.onKeyEvent(event)) return true
        return super.dispatchKeyEvent(event)
    }

    /** 左摇杆轴值。 */
    override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
        if (event.action == MotionEvent.ACTION_MOVE && RemoteMap.onMotionEvent(event)) {
            return true
        }
        return super.dispatchGenericMotionEvent(event)
    }

    // WiFi 省电会让 MJPEG 帧成批到达，看起来"每隔几秒卡一下"。
    // 拿一个高性能 WiFi 锁，退到后台再释放。
    private var wifiLock: WifiManager.WifiLock? = null

    private fun acquireWifiLock() {
        try {
            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            if (wifiLock == null) {
                val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                } else {
                    @Suppress("DEPRECATION")
                    WifiManager.WIFI_MODE_FULL_HIGH_PERF
                }
                wifiLock = wm.createWifiLock(mode, "qrobot:stream")
            }
            wifiLock?.setReferenceCounted(false)
            if (wifiLock?.isHeld != true) wifiLock?.acquire()
        } catch (e: Throwable) {
            android.util.Log.w("QRobot", "wifi lock acquire failed: " + e.message)
        }
    }

    private fun releaseWifiLock() {
        try {
            if (wifiLock?.isHeld == true) wifiLock?.release()
        } catch (_: Throwable) {
        }
    }

    override fun onPause() {
        try { if (::webView.isInitialized) webView.removeCallbacks(rcLogRunnable) } catch (_: Throwable) {}
        try { RcStick.stop() } catch (_: Throwable) {}
        releaseWifiLock()
        super.onPause()
        RemoteMap.releaseAll()   // 退到后台立刻停车，避免摇杆卡在“前进”
    }


    /**
     * APP从系统设置（例如WiFi设置）返回前台时，
     * 自动通知网页重新连接摄像头MJPEG流。
     */
    override fun onResume() {
        super.onResume()
        acquireWifiLock()   // 流媒体期间别让 WiFi 进省电

        // 把遥控映射的日志也镜像到网页日志里（诊断页用完返回时会重新装回来）
        RemoteMap.setListener { msg -> pushToWebLog(msg) }

        // 云卓 G20 的摇杆/按键不会进安卓输入系统，只能用 RCSDK 主动取通道值
        RcStick.setListener { msg ->
            pushToWebLog(msg)
            if (msg.startsWith("[RC] 遥控器已连接")) setRcStatus("已连接 " + RcStick.deviceName())
            else if (msg.startsWith("[RC] 遥控器已断开")) setRcStatus("已断开")
            else if (msg.startsWith("[RC] 遥控器连接失败")) setRcStatus("连接失败")
            else if (msg.startsWith("[RC] 心跳")) setRcStatus(if (RcStick.isConnected()) "已连接 " + RcStick.deviceName() else "未连接")
            else if (msg.startsWith("[RC] SDK 初始化异常")) setRcStatus("SDK 异常")
        }
        pushToWebLog("[RC] Activity 就绪，SDK 初始化=" + RcStick.isInitialized())

        // 摇杆更新通过 PageDrive 合并，离散动作沿用页面按钮。
        PageDrive.attach(webView) { r -> webView.post(r) }
        RcStick.start(this)
        // 通道值日志已按要求关闭：startRcChannelLog() 不再调用

        if (::webView.isInitialized) {
            webView.postDelayed({
                webView.evaluateJavascript(
                    "if (window.resumeAppVideo) window.resumeAppVideo();",
                    null
                )
            }, 500)
        }
    }

    private val rcLogRunnable = object : Runnable {
        private var lastLine = ""
        override fun run() {
            try {
                if (RcStick.channelCount > 0) {
                    val line = RcStick.channelsLine()
                    if (line != lastLine) {
                        lastLine = line
                        pushToWebLog(line)
                    }
                }
            } catch (_: Throwable) {}
            if (::webView.isInitialized) webView.postDelayed(this, 400)
        }
    }

    private fun startRcChannelLog() {
        if (!::webView.isInitialized) return
        webView.removeCallbacks(rcLogRunnable)
        webView.postDelayed(rcLogRunnable, 800)
    }

    private fun setRcStatus(text: String) {
        try {
            if (!::webView.isInitialized) return
            val safe = text.replace("'", "").replace("\\", "")
            webView.evaluateJavascript(
                "if(window.onRcStatus)onRcStatus('" + safe + "');", null)
        } catch (_: Throwable) {}
    }

    private fun pushToWebLog(msg: String) {
        if (!::webView.isInitialized) return
        webView.post {
            webView.evaluateJavascript(
                "if (typeof log === 'function') { log(${org.json.JSONObject.quote(msg)}); }",
                null
            )
        }
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun getGear(): String {
        return try {
            RcStick.currentGear()
        } catch (e: Throwable) {
            ""
        }
    }

    @JavascriptInterface
    fun openWifiSettings() {
            runOnUiThread {
                try {
                    startActivity(Intent(Settings.ACTION_WIFI_SETTINGS))
                } catch (_: Exception) {
                    startActivity(Intent(Settings.ACTION_WIRELESS_SETTINGS))
                }
            }
        }

        /**
         * V1.17：
         * 点击网页中的 AVI 后，先从 ESP32 下载到 APP 缓存，
         * 然后明确调用 G20 已安装的 mpv-android（is.xyz.mpv）播放。
         *
         * 不再使用 APP 自己逐帧解析 MJPEG，因此播放流畅度由 mpv 负责。
         */
        @JavascriptInterface
        fun playAvi(url: String, fileName: String) {
            val safeName = sanitizeFileName(fileName.ifBlank { "video.avi" })

            runOnUiThread {
                Toast.makeText(
                    this@MainActivity,
                    "正在下载 $safeName，完成后用 mpv 播放",
                    Toast.LENGTH_SHORT
                ).show()
            }
            notifyWebLog("正在准备 mpv 播放：$safeName")

            ioExecutor.execute {
                try {
                    cleanupOldAviCache()

                    val finalUrl = resolveMediaUrl(url)
                    notifyWebLog("AVI URL: $finalUrl")
                    val cacheFile = File(
                        cacheDir,
                        "qrobot_avi_${System.currentTimeMillis()}_$safeName"
                    )

                    downloadAviWithProgress(finalUrl, cacheFile, safeName)

                    if (!cacheFile.exists() || cacheFile.length() <= 1024L) {
                        throw IllegalStateException("AVI下载文件异常，大小=${cacheFile.length()} bytes")
                    }

                    runOnUiThread {
                        openAviWithMpv(cacheFile, safeName)
                    }

                    notifyWebLog("已调用 mpv 播放：$safeName")
                } catch (e: Exception) {
                    val msg = "AVI 打开失败：${e.message ?: "未知错误"}"
                    notifyWebLog(msg)
                    runOnUiThread {
                        Toast.makeText(
                            this@MainActivity,
                            msg,
                            Toast.LENGTH_LONG
                        ).show()
                    }
                }
            }
        }

        @JavascriptInterface
        fun isMediaZipDownloadActive(): Boolean = mediaZipDownloadActive.get()

        /**
         * 下载 ESP32 生成的 media.zip，并由 APP 自动解压到公共 Downloads/QRobot/。
         * 不依赖 G20 的系统 ZIP 应用。
         */
        @JavascriptInterface
        fun downloadAndExtractZip(url: String) {
            if (!mediaZipDownloadActive.compareAndSet(false, true)) return
            runOnUiThread {
                Toast.makeText(this@MainActivity, "正在打包下载并解压…", Toast.LENGTH_SHORT).show()
            }
            ioExecutor.execute {
                var tempZip: File? = null
                try {
                    // 保留绝对下载地址的端口，也兼容旧固件的相对导出地址。
                    val finalUrl = resolveEspUrl(url)

                    tempZip = File(cacheDir, "media_${System.currentTimeMillis()}.zip")
                    downloadHttpToFile(finalUrl, tempZip)

                    // 空 ZIP 仅含 22 字节的中央目录结束记录。
                    if (tempZip.length() < 22L) {
                        throw IllegalStateException("ZIP下载文件异常，大小=${tempZip.length()} bytes")
                    }
                    notifyWebLog("压缩包下载完成，大小 ${(tempZip.length() / 1024.0 / 1024.0).let { String.format("%.1f", it) }}MB")

                    // 同时保留一份原始 ZIP，方便后续拷贝到电脑。
                    FileInputStream(tempZip).use { input ->
                        saveStreamToDownloads("media.zip", "application/zip", input)
                    }

                    val extractedCount = extractZipToDownloads(tempZip)
                    val msg = "解压完成：$extractedCount 个文件，位置 Downloads/QRobot"
                    notifyWebLog(msg)
                    runOnUiThread {
                        Toast.makeText(this@MainActivity, msg, Toast.LENGTH_LONG).show()
                    }
                } catch (e: Exception) {
                    val msg = "压缩包下载/解压失败：${e.message ?: "未知错误"}"
                    notifyWebLog(msg)
                    runOnUiThread {
                        Toast.makeText(this@MainActivity, msg, Toast.LENGTH_LONG).show()
                    }
                } finally {
                    tempZip?.delete()
                    mediaZipDownloadActive.set(false)
                }
            }
        }
    }

    /**
     * 使用 FileProvider 将缓存 AVI 授权给 mpv。
     * 这里明确指定 is.xyz.mpv，避免 G20 弹出系统“选择播放器”界面。
     */

    private fun showAviProgress(name: String) {
        runOnUiThread {
            aviProgressDialog?.dismiss()
            aviProgressDialog = ProgressDialog(this).apply {
                setTitle("下载视频")
                setMessage("准备下载 $name")
                setProgressStyle(ProgressDialog.STYLE_HORIZONTAL)
                isIndeterminate = false
                max = 100
                setCancelable(false)
                show()
            }
        }
    }

    private fun closeAviProgress() {
        runOnUiThread {
            aviProgressDialog?.dismiss()
            aviProgressDialog = null
        }
    }

    /**
     * AVI 专用下载：
     * 不使用系统 DownloadManager，
     * 下载完成后立即交给 mpv。
     */
    private fun downloadAviWithProgress(url: String, target: File, name: String) {
        showAviProgress(name)

        val conn = URL(url).openConnection() as HttpURLConnection
        conn.connectTimeout = 15000
        conn.readTimeout = 180000
        conn.requestMethod = "GET"
        conn.setRequestProperty("Connection", "close")

        try {
            conn.connect()

            if (conn.responseCode !in 200..299) {
                throw IllegalStateException("HTTP ${conn.responseCode}")
            }

            val total = conn.contentLengthLong
            var current = 0L

            conn.inputStream.use { input ->
                FileOutputStream(target).use { output ->
                    val buffer = ByteArray(64 * 1024)

                    while (true) {
                        val len = input.read(buffer)
                        if (len <= 0) break

                        output.write(buffer, 0, len)
                        current += len

                        runOnUiThread {
                            if (total > 0) {
                                val percent = (current * 100 / total).toInt()
                                aviProgressDialog?.progress = percent
                                aviProgressDialog?.setMessage(
                                    "${current / 1024} KB / ${total / 1024} KB"
                                )
                            } else {
                                aviProgressDialog?.setMessage(
                                    "已下载 ${current / 1024} KB"
                                )
                            }
                        }
                    }

                    output.flush()
                }
            }

        } finally {
            conn.disconnect()
            closeAviProgress()
        }
    }

    private fun openAviWithMpv(file: File, displayName: String) {
        if (!file.exists() || file.length() <= 0L) {
            throw IllegalStateException("AVI 文件为空")
        }

        val mpvPackage = "is.xyz.mpv"

        // 先确认 mpv 确实已经安装。
        try {
            @Suppress("DEPRECATION")
            packageManager.getPackageInfo(mpvPackage, 0)
        } catch (_: Exception) {
            throw IllegalStateException("未检测到 mpv，请先在 G20 安装 mpv-android")
        }

        val uri = FileProvider.getUriForFile(
            this,
            "${packageName}.fileprovider",
            file
        )

        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "video/x-msvideo")
            setPackage(mpvPackage)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

            // 某些 Android 版本/播放器需要 ClipData 才能完整继承 URI 读取权限。
            clipData = ClipData.newRawUri(displayName, uri)

            // mpv 可直接通过 ACTION_VIEW 打开 content:// AVI；标题 extra 即使被忽略也不影响播放。
            putExtra("title", displayName)
        }

        try {
            startActivity(intent)
        } catch (e: Exception) {
            throw IllegalStateException("无法启动 mpv：${e.message ?: "未知错误"}")
        }
    }

    /**
     * 删除 24 小时以前的 AVI 播放缓存，避免长期使用占用 G20 存储空间。
     * 当前正在播放的新文件不会被删除。
     */
    private fun cleanupOldAviCache() {
        val expireBefore = System.currentTimeMillis() - 24L * 60L * 60L * 1000L

        cacheDir.listFiles()?.forEach { file ->
            if (
                file.isFile &&
                file.name.startsWith("qrobot_avi_") &&
                file.lastModified() < expireBefore
            ) {
                try {
                    file.delete()
                } catch (_: Exception) {
                }
            }
        }
    }

    private fun resolveEspUrl(url: String): String {
        val value = url.trim()
        if (value.startsWith("http://") || value.startsWith("https://")) {
            return value
        }
        return URL(URL(ESP_BASE_URL), value).toString()
    }

    // 媒体文件统一走 ESP32 82 端口，避免控制端口和大文件下载冲突
    private fun resolveMediaUrl(url: String): String {
        val value = url.trim()

        if (value.startsWith("http://") || value.startsWith("https://")) {
            val uri = Uri.parse(value)

            // 已经是82端口，原样返回。
            if (uri.host == "192.168.4.1" && uri.port == 82) {
                return value
            }

            // 若网页传来80端口的 /sd/file?path=...，提取path并转换为82端口下载接口。
            val pathArg = try {
                uri.getQueryParameter("path")
            } catch (_: Exception) {
                null
            }

            if (!pathArg.isNullOrBlank()) {
                return ESP_DOWNLOAD_BASE_URL +
                    "download/file?path=" +
                    pathArg
            }

            return value
        }

        // 相对的 /sd/file?path=... 同样转换到82端口。
        val absolute80 = resolveEspUrl(value)
        val uri = Uri.parse(absolute80)
        val pathArg = try {
            uri.getQueryParameter("path")
        } catch (_: Exception) {
            null
        }

        if (!pathArg.isNullOrBlank()) {
            return ESP_DOWNLOAD_BASE_URL +
                "download/file?path=" +
                pathArg
        }

        // 已经是 download/file 相对地址。
        if (value.trimStart('/').startsWith("download/file")) {
            return ESP_DOWNLOAD_BASE_URL + value.trimStart('/')
        }

        return absolute80
    }

    private fun sanitizeFileName(name: String): String {
        return name
            .substringAfterLast('/')
            .substringAfterLast('\\')
            .replace(Regex("[^A-Za-z0-9._()\\-\\u4e00-\\u9fff]"), "_")
            .take(120)
            .ifBlank { "file" }
    }

    private fun downloadHttpToFile(url: String, target: File) {
        val connection = (URL(url).openConnection() as HttpURLConnection).apply {
            connectTimeout = 15000
            readTimeout = 60000
            requestMethod = "GET"
            useCaches = false
            setRequestProperty("Connection", "close")
        }

        try {
            connection.connect()
            if (connection.responseCode !in 200..299) {
                throw IllegalStateException("HTTP ${connection.responseCode}")
            }

            val expectedBytes = connection.contentLengthLong
            val receivedBytes = connection.inputStream.use { input ->
                FileOutputStream(target).use { output -> input.copyTo(output, 64 * 1024) }
            }
            if (expectedBytes >= 0L && receivedBytes != expectedBytes) {
                throw IllegalStateException("下载未完成，收到 $receivedBytes / $expectedBytes 字节")
            }
        } finally {
            connection.disconnect()
        }
    }

    private fun extractZipToDownloads(zipFile: File): Int {
        var count = 0
        ZipInputStream(FileInputStream(zipFile).buffered()).use { zis ->
            while (true) {
                val entry = zis.nextEntry ?: break
                try {
                    if (entry.isDirectory) continue

                    val cleanPath = sanitizeZipEntryPath(entry.name) ?: continue
                    val mime = resolveDownloadMimeType(cleanPath, null)
                    saveStreamToDownloads(cleanPath, mime, zis)
                    count++
                } finally {
                    zis.closeEntry()
                }
            }
        }
        return count
    }

    /** 防止 ../ 等 ZIP 路径穿越，同时保留 photos/videos 子目录。 */
    private fun sanitizeZipEntryPath(raw: String): String? {
        val parts = raw.replace('\\', '/')
            .split('/')
            .filter { it.isNotBlank() && it != "." && it != ".." }
            .map { sanitizeFileName(it) }
            .filter { it.isNotBlank() }

        if (parts.isEmpty()) return null
        return parts.joinToString("/")
    }

    private fun saveStreamToDownloads(relativeName: String, mimeType: String, input: InputStream) {
        val normalized = relativeName
            .replace('\\', '/')
            .trimStart('/')
            .split('/')
            .filter { it.isNotBlank() && it != "." && it != ".." }
            .joinToString("/") { sanitizeFileName(it) }

        if (normalized.isBlank()) {
            throw IllegalArgumentException("文件名为空")
        }

        val fileName = normalized.substringAfterLast('/')
        val subDir = normalized.substringBeforeLast('/', "")
        val relativeDir = if (subDir.isBlank()) {
            "Download/QRobot"
        } else {
            "Download/QRobot/$subDir"
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, fileName)
                put(MediaStore.MediaColumns.MIME_TYPE, mimeType)
                put(MediaStore.MediaColumns.RELATIVE_PATH, relativeDir)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }

            val collection = MediaStore.Downloads.EXTERNAL_CONTENT_URI
            val uri = contentResolver.insert(collection, values)
                ?: throw IllegalStateException("无法在 Downloads/QRobot 创建文件：$normalized")

            try {
                contentResolver.openOutputStream(uri, "w").use { output ->
                    if (output == null) {
                        throw IllegalStateException("无法打开输出流：$normalized")
                    }
                    input.copyTo(output, 64 * 1024)
                    output.flush()
                }

                val done = ContentValues().apply {
                    put(MediaStore.MediaColumns.IS_PENDING, 0)
                }
                contentResolver.update(uri, done, null, null)
            } catch (e: Exception) {
                contentResolver.delete(uri, null, null)
                throw e
            }
        } else {
            @Suppress("DEPRECATION")
            val downloads = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
            val dir = File(downloads, if (subDir.isBlank()) "QRobot" else "QRobot/$subDir")

            if (!dir.exists() && !dir.mkdirs()) {
                throw IllegalStateException("无法创建目录：${dir.absolutePath}")
            }

            val target = File(dir, fileName)
            FileOutputStream(target).use { output ->
                input.copyTo(output, 64 * 1024)
                output.flush()
            }

            if (!target.exists() || target.length() <= 0L) {
                throw IllegalStateException("文件保存失败：${target.absolutePath}")
            }
        }

        notifyWebLog("文件已保存：Downloads/QRobot/$normalized")
    }

    private fun notifyWebLog(message: String) {
        runOnUiThread {
            if (!::webView.isInitialized) return@runOnUiThread
            val quoted = JSONObject.quote(message)
            webView.evaluateJavascript(
                "if (typeof log === 'function') { log($quoted); }",
                null
            )
        }
    }

    /**
     * 普通下载仍保留：照片、其他文件或网页 fallback 都可以继续下载。
     */
    private fun resolveDownloadFileName(
        url: String,
        contentDisposition: String?,
        mimeType: String?
    ): String {
        val uri = Uri.parse(url)

        val sdPath = uri.getQueryParameter("path")
        if (!sdPath.isNullOrBlank()) {
            val name = sdPath.substringAfterLast('/')
            if (name.isNotBlank()) return name
        }

        if (uri.path?.endsWith("/sd/export") == true) {
            return "media.zip"
        }

        return android.webkit.URLUtil.guessFileName(url, contentDisposition, mimeType)
    }

    private fun resolveDownloadMimeType(fileName: String, serverMimeType: String?): String {
        val lower = fileName.lowercase()
        return when {
            lower.endsWith(".avi") -> "video/x-msvideo"
            lower.endsWith(".mjpeg") -> "video/x-motion-jpeg"
            lower.endsWith(".zip") -> "application/zip"
            lower.endsWith(".jpg") || lower.endsWith(".jpeg") -> "image/jpeg"
            lower.endsWith(".png") -> "image/png"
            !serverMimeType.isNullOrBlank() -> serverMimeType
            else -> "application/octet-stream"
        }
    }

    private fun downloadFile(
        url: String,
        userAgent: String?,
        contentDisposition: String?,
        mimeType: String?
    ) {
        try {
            val fileName = resolveDownloadFileName(url, contentDisposition, mimeType)
            val finalMimeType = resolveDownloadMimeType(fileName, mimeType)

            val downloadUri = Uri.parse(resolveEspUrl(url))
            if (downloadUri.scheme != "http" && downloadUri.scheme != "https") {
                throw IllegalArgumentException("不支持的下载地址: $downloadUri")
            }

            val request = DownloadManager.Request(downloadUri)
            request.addRequestHeader("User-Agent", userAgent ?: "")
            request.setMimeType(finalMimeType)
            request.setTitle(fileName)
            request.setDescription("正在下载 $fileName")
            request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fileName)

            val manager = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            manager.enqueue(request)
        } catch (e: Exception) {
            notifyWebLog("下载失败：${e.message ?: "未知错误"}")
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
    }

    override fun onDestroy() {
        ioExecutor.shutdownNow()
        webView.stopLoading()
        webView.destroy()
        super.onDestroy()
    }
}



