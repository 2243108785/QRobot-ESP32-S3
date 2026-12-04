package com.qrobot.g20

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Rect
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Bundle
import android.os.SystemClock
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.WindowManager
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import java.io.File
import java.io.RandomAccessFile
import java.util.concurrent.CountDownLatch
import kotlin.math.max
import kotlin.math.min

/**
 * V1.15 平滑 AVI 播放器
 *
 * 针对本项目 ESP32 生成的 AVI：
 * - 视频：MJPEG，chunk = 00dc / 00db
 * - 音频：PCM 16 kHz / 16-bit / mono，chunk = 01wb
 *
 * V1.15 相比 V1.14：
 * 1. ImageView -> SurfaceView，后台线程直接绘制，不再每帧 runOnUiThread；
 * 2. 解码落后时主动跳过过期帧，保持真实播放时间，不再越播越慢；
 * 3. 复用 JPEG 输入缓冲区，减少 ByteArray 分配；
 * 4. 使用 RGB_565 解码，降低 G20 解码和内存压力；
 * 5. 状态栏约 4 Hz 更新一次，不再每帧刷新 TextView。
 */
class AviPlayerActivity : AppCompatActivity(), SurfaceHolder.Callback {

    companion object {
        const val EXTRA_FILE_PATH = "file_path"
        const val EXTRA_FILE_NAME = "file_name"
        private const val AUDIO_SAMPLE_RATE = 16000
        private const val STATUS_UPDATE_MS = 250L
    }

    private data class AviChunk(val offset: Long, val size: Int)

    private data class AviInfo(
        val frames: List<AviChunk>,
        val audioChunks: List<AviChunk>,
        val microSecPerFrame: Long,
        val maxFrameSize: Int
    )

    private lateinit var surfaceView: SurfaceView
    private lateinit var titleView: TextView
    private lateinit var statusView: TextView
    private lateinit var playPauseButton: Button
    private lateinit var closeButton: Button

    private lateinit var videoFile: File
    private var aviInfo: AviInfo? = null
    @Volatile private var surfaceReady = false

    @Volatile private var playbackGeneration = 0
    @Volatile private var paused = false
    @Volatile private var playbackRunning = false
    @Volatile private var currentFrame = 0

    private var videoThread: Thread? = null
    private var audioThread: Thread? = null
    @Volatile private var audioTrack: AudioTrack? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_avi_player)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        surfaceView = findViewById(R.id.aviSurface)
        surfaceView.holder.addCallback(this)

        titleView = findViewById(R.id.aviTitle)
        statusView = findViewById(R.id.aviStatus)
        playPauseButton = findViewById(R.id.btnAviPlayPause)
        closeButton = findViewById(R.id.btnAviClose)

        val path = intent.getStringExtra(EXTRA_FILE_PATH)
        val displayName = intent.getStringExtra(EXTRA_FILE_NAME) ?: "AVI录像"

        if (path.isNullOrBlank()) {
            Toast.makeText(this, "AVI 文件路径无效", Toast.LENGTH_LONG).show()
            finish()
            return
        }

        videoFile = File(path)
        titleView.text = displayName
        playPauseButton.isEnabled = false
        statusView.text = "正在解析 AVI…"

        closeButton.setOnClickListener { finish() }

        playPauseButton.setOnClickListener {
            val info = aviInfo ?: return@setOnClickListener
            if (!playbackRunning) {
                currentFrame = 0
                startPlaybackWhenReady(info)
            } else {
                togglePause()
            }
        }

        Thread {
            try {
                val info = parseAvi(videoFile)
                if (info.frames.isEmpty()) {
                    throw IllegalStateException("AVI 中没有找到 MJPEG 视频帧")
                }
                aviInfo = info

                runOnUiThread {
                    playPauseButton.isEnabled = true
                    val fps = 1_000_000.0 / info.microSecPerFrame
                    statusView.text = buildString {
                        append("${info.frames.size} 帧 · ${String.format("%.2f", fps)} fps")
                        if (fps < 8.0) append(" · 源帧率较低")
                        if (info.audioChunks.isNotEmpty()) append(" · PCM音频")
                    }
                    startPlaybackWhenReady(info)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    statusView.text = "无法解析：${e.message ?: "未知错误"}"
                    Toast.makeText(
                        this,
                        "AVI 播放失败：${e.message ?: "未知错误"}",
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
        }.start()
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        surfaceReady = true
        aviInfo?.let { info ->
            if (!playbackRunning && currentFrame == 0) {
                startPlayback(info)
            }
        }
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        surfaceReady = false
        stopPlaybackThreadsOnly()
    }

    override fun surfaceChanged(
        holder: SurfaceHolder,
        format: Int,
        width: Int,
        height: Int
    ) = Unit

    private fun startPlaybackWhenReady(info: AviInfo) {
        if (surfaceReady) {
            startPlayback(info)
        } else {
            statusView.text = "等待视频画面初始化…"
        }
    }

    private fun startPlayback(info: AviInfo) {
        if (!surfaceReady) return

        stopPlaybackThreadsOnly()

        val generation = playbackGeneration + 1
        playbackGeneration = generation
        paused = false
        playbackRunning = true
        currentFrame = 0

        runOnUiThread {
            playPauseButton.text = "暂停"
        }

        val startLatch = CountDownLatch(1)

        if (info.audioChunks.isNotEmpty()) {
            audioThread = Thread {
                playAudio(info, startLatch, generation)
            }.also {
                it.name = "QRobot-AviAudio"
                it.start()
            }
        }

        videoThread = Thread {
            val holder = surfaceView.holder
            val framePeriodNs = max(1L, info.microSecPerFrame) * 1000L
            val jpegBuffer = ByteArray(max(1, info.maxFrameSize))
            val decodeOptions = BitmapFactory.Options().apply {
                inPreferredConfig = Bitmap.Config.RGB_565
                inDither = false
            }

            var nextFrameTimeNs = SystemClock.elapsedRealtimeNanos()
            var lastStatusMs = 0L

            startLatch.countDown()

            try {
                RandomAccessFile(videoFile, "r").use { raf ->
                    while (
                        generation == playbackGeneration &&
                        currentFrame < info.frames.size &&
                        surfaceReady
                    ) {
                        // 暂停时保持当前位置；恢复后从当前时刻重新建立节拍。
                        while (paused && generation == playbackGeneration) {
                            SystemClock.sleep(20)
                            nextFrameTimeNs = SystemClock.elapsedRealtimeNanos()
                        }
                        if (generation != playbackGeneration || !surfaceReady) break

                        val nowBefore = SystemClock.elapsedRealtimeNanos()

                        // 如果已经严重落后，直接跳过已经“过期”的帧。
                        // 这是 V1.15 最关键的改动：保持实际时间轴，而不是越播越慢。
                        if (nowBefore > nextFrameTimeNs + framePeriodNs) {
                            val lateFrames =
                                ((nowBefore - nextFrameTimeNs) / framePeriodNs).toInt()
                            val canSkip = info.frames.size - 1 - currentFrame
                            val skip = min(lateFrames, max(0, canSkip))
                            if (skip > 0) {
                                currentFrame += skip
                                nextFrameTimeNs += skip.toLong() * framePeriodNs
                            }
                        }

                        // 当前帧时间还没到，短暂等待。
                        val waitNs = nextFrameTimeNs - SystemClock.elapsedRealtimeNanos()
                        if (waitNs > 1_000_000L) {
                            SystemClock.sleep(waitNs / 1_000_000L)
                        }

                        if (
                            generation != playbackGeneration ||
                            currentFrame >= info.frames.size ||
                            !surfaceReady
                        ) break

                        val chunk = info.frames[currentFrame]
                        if (chunk.size > jpegBuffer.size) {
                            currentFrame++
                            nextFrameTimeNs += framePeriodNs
                            continue
                        }

                        raf.seek(chunk.offset)
                        raf.readFully(jpegBuffer, 0, chunk.size)

                        val bitmap = BitmapFactory.decodeByteArray(
                            jpegBuffer,
                            0,
                            chunk.size,
                            decodeOptions
                        )

                        if (bitmap != null) {
                            drawFrame(holder, bitmap)
                            bitmap.recycle()
                        }

                        currentFrame++
                        nextFrameTimeNs += framePeriodNs

                        // UI 状态最多每 250 ms 更新一次，避免挤占主线程。
                        val nowMs = SystemClock.elapsedRealtime()
                        if (nowMs - lastStatusMs >= STATUS_UPDATE_MS) {
                            lastStatusMs = nowMs
                            val frameNo = currentFrame
                            val elapsedSec =
                                (frameNo * info.microSecPerFrame) / 1_000_000.0
                            val totalSec =
                                (info.frames.size * info.microSecPerFrame) / 1_000_000.0
                            runOnUiThread {
                                if (generation == playbackGeneration) {
                                    statusView.text = String.format(
                                        "%d/%d 帧 · %.1f/%.1f s%s",
                                        frameNo,
                                        info.frames.size,
                                        elapsedSec,
                                        totalSec,
                                        if (info.audioChunks.isNotEmpty()) " · PCM音频" else ""
                                    )
                                }
                            }
                        }
                    }
                }
            } catch (_: InterruptedException) {
                // 正常停止。
            } catch (e: Exception) {
                runOnUiThread {
                    if (generation == playbackGeneration) {
                        statusView.text = "播放异常：${e.message ?: "未知错误"}"
                    }
                }
            }

            if (generation == playbackGeneration) {
                playbackRunning = false
                runOnUiThread {
                    playPauseButton.text = "重播"
                    statusView.text = "播放完成 · ${info.frames.size} 帧"
                }
            }
        }.also {
            it.name = "QRobot-AviVideo"
            it.priority = Thread.NORM_PRIORITY + 1
            it.start()
        }
    }

    private fun drawFrame(holder: SurfaceHolder, bitmap: Bitmap) {
        var canvas: Canvas? = null
        try {
            canvas = holder.lockCanvas() ?: return
            canvas.drawColor(Color.BLACK)

            val cw = canvas.width
            val ch = canvas.height
            if (cw <= 0 || ch <= 0 || bitmap.width <= 0 || bitmap.height <= 0) return

            val srcRatio = bitmap.width.toFloat() / bitmap.height.toFloat()
            val dstRatio = cw.toFloat() / ch.toFloat()

            val dst: Rect
            if (srcRatio > dstRatio) {
                val h = (cw / srcRatio).toInt()
                val top = (ch - h) / 2
                dst = Rect(0, top, cw, top + h)
            } else {
                val w = (ch * srcRatio).toInt()
                val left = (cw - w) / 2
                dst = Rect(left, 0, left + w, ch)
            }

            canvas.drawBitmap(bitmap, null, dst, null)
        } finally {
            if (canvas != null) {
                try {
                    holder.unlockCanvasAndPost(canvas)
                } catch (_: Exception) {
                }
            }
        }
    }

    private fun playAudio(info: AviInfo, startLatch: CountDownLatch, generation: Int) {
        val minBuffer = AudioTrack.getMinBufferSize(
            AUDIO_SAMPLE_RATE,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT
        )
        if (minBuffer <= 0) return

        val track = AudioTrack(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MOVIE)
                .build(),
            AudioFormat.Builder()
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(AUDIO_SAMPLE_RATE)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .build(),
            max(minBuffer * 4, 8192),
            AudioTrack.MODE_STREAM,
            AudioManager.AUDIO_SESSION_ID_GENERATE
        )
        audioTrack = track

        try {
            startLatch.await()
            if (generation != playbackGeneration) return

            track.play()

            RandomAccessFile(videoFile, "r").use { raf ->
                val buffer = ByteArray(8192)

                for (chunk in info.audioChunks) {
                    if (generation != playbackGeneration) break

                    while (paused && generation == playbackGeneration) {
                        if (track.playState == AudioTrack.PLAYSTATE_PLAYING) {
                            track.pause()
                        }
                        SystemClock.sleep(20)
                    }

                    if (generation != playbackGeneration) break
                    if (track.playState != AudioTrack.PLAYSTATE_PLAYING) track.play()

                    raf.seek(chunk.offset)
                    var remain = chunk.size

                    while (remain > 0 && generation == playbackGeneration) {
                        while (paused && generation == playbackGeneration) {
                            if (track.playState == AudioTrack.PLAYSTATE_PLAYING) {
                                track.pause()
                            }
                            SystemClock.sleep(20)
                        }

                        if (generation != playbackGeneration) break
                        if (track.playState != AudioTrack.PLAYSTATE_PLAYING) track.play()

                        val n = min(remain, buffer.size)
                        raf.readFully(buffer, 0, n)
                        track.write(buffer, 0, n, AudioTrack.WRITE_BLOCKING)
                        remain -= n
                    }
                }
            }
        } catch (_: InterruptedException) {
        } catch (_: Exception) {
            // 音频失败不阻断视频。
        } finally {
            try {
                track.stop()
            } catch (_: Exception) {
            }
            try {
                track.release()
            } catch (_: Exception) {
            }
            if (audioTrack === track) audioTrack = null
        }
    }

    private fun togglePause() {
        paused = !paused
        if (paused) {
            try {
                audioTrack?.pause()
            } catch (_: Exception) {
            }
            playPauseButton.text = "继续"
        } else {
            try {
                audioTrack?.play()
            } catch (_: Exception) {
            }
            playPauseButton.text = "暂停"
        }
    }

    private fun stopPlaybackThreadsOnly() {
        playbackGeneration++
        paused = false

        try {
            audioTrack?.pause()
        } catch (_: Exception) {
        }
        try {
            audioTrack?.flush()
        } catch (_: Exception) {
        }

        videoThread?.interrupt()
        audioThread?.interrupt()

        videoThread = null
        audioThread = null
        audioTrack = null
        playbackRunning = false
    }

    private fun parseAvi(file: File): AviInfo {
        if (!file.exists() || file.length() < 64) {
            throw IllegalStateException("AVI 文件为空或不存在")
        }

        val headerSize = min(file.length(), 1024L * 1024L).toInt()
        val header = ByteArray(headerSize)
        RandomAccessFile(file, "r").use { raf ->
            raf.readFully(header)
        }

        if (
            header.size < 12 ||
            String(header, 0, 4, Charsets.US_ASCII) != "RIFF"
        ) {
            throw IllegalStateException("不是 RIFF AVI 文件")
        }

        val aviMarker = findBytes(header, "AVI ".toByteArray(Charsets.US_ASCII))
        if (aviMarker < 0) throw IllegalStateException("缺少 AVI 标记")

        var microSecPerFrame = 200_000L
        val avih = findBytes(header, "avih".toByteArray(Charsets.US_ASCII))
        if (avih >= 0 && avih + 12 <= header.size) {
            val value = readLe32(header, avih + 8)
            if (value in 1..10_000_000L) microSecPerFrame = value
        }

        val movi = findBytes(header, "movi".toByteArray(Charsets.US_ASCII))
        if (movi < 0) throw IllegalStateException("缺少 movi 数据区")

        val frames = ArrayList<AviChunk>()
        val audio = ArrayList<AviChunk>()
        var maxFrameSize = 1

        RandomAccessFile(file, "r").use { raf ->
            var pos = movi.toLong() + 4L
            val end = raf.length()
            val idBytes = ByteArray(4)

            while (pos + 8 <= end) {
                raf.seek(pos)
                raf.readFully(idBytes)
                val id = String(idBytes, Charsets.US_ASCII)
                val size = readLe32(raf)
                val dataPos = pos + 8

                if (
                    size < 0 ||
                    size > Int.MAX_VALUE ||
                    dataPos + size > end
                ) break

                val intSize = size.toInt()

                when (id) {
                    "00dc", "00db" -> {
                        frames.add(AviChunk(dataPos, intSize))
                        if (intSize > maxFrameSize) maxFrameSize = intSize
                    }
                    "01wb" -> audio.add(AviChunk(dataPos, intSize))
                }

                pos = dataPos + size + (size and 1L)
            }
        }

        return AviInfo(
            frames = frames,
            audioChunks = audio,
            microSecPerFrame = microSecPerFrame,
            maxFrameSize = maxFrameSize
        )
    }

    private fun findBytes(source: ByteArray, target: ByteArray): Int {
        if (target.isEmpty() || source.size < target.size) return -1
        outer@ for (i in 0..source.size - target.size) {
            for (j in target.indices) {
                if (source[i + j] != target[j]) continue@outer
            }
            return i
        }
        return -1
    }

    private fun readLe32(bytes: ByteArray, offset: Int): Long {
        return (bytes[offset].toLong() and 0xFF) or
            ((bytes[offset + 1].toLong() and 0xFF) shl 8) or
            ((bytes[offset + 2].toLong() and 0xFF) shl 16) or
            ((bytes[offset + 3].toLong() and 0xFF) shl 24)
    }

    private fun readLe32(raf: RandomAccessFile): Long {
        val b0 = raf.readUnsignedByte().toLong()
        val b1 = raf.readUnsignedByte().toLong()
        val b2 = raf.readUnsignedByte().toLong()
        val b3 = raf.readUnsignedByte().toLong()
        return b0 or (b1 shl 8) or (b2 shl 16) or (b3 shl 24)
    }

    override fun onDestroy() {
        stopPlaybackThreadsOnly()
        if (::videoFile.isInitialized) {
            videoFile.delete()
        }
        super.onDestroy()
    }
}
