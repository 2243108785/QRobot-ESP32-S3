# -*- coding: utf-8 -*-
"""协调摄像头重建和取帧，并让 APP 先恢复视频、再完成自动对焦。"""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once("bool applyCameraFramesizeSafe(int fs);\n\n\nWiFiServer", """bool applyCameraFramesizeSafe(int fs, bool restoreFocus = true);

WiFiServer""")
    once("volatile bool cameraRebuilding = false;", """volatile bool cameraRebuilding = false;
static SemaphoreHandle_t cameraOperationMutex = nullptr;
static volatile int cameraActiveFramesize = -1;
static volatile uint32_t cameraChangeStartedMs = 0;
enum class CameraSwitchState : uint8_t { Idle, Pending, Ready, Failed };
static volatile CameraSwitchState cameraSwitchState = CameraSwitchState::Idle;
static volatile uint32_t cameraSwitchId = 0;
static int pendingQualityLog = -1;
static uint32_t qualityLogDueMs = 0;
static TaskHandle_t cameraConfigTaskHandle = nullptr;
static bool cameraSwitchWatchAp = false;  // 由 cameraOperationMutex 保护
static volatile uint32_t cameraApWatchStarted = 0;
static volatile uint32_t cameraApRestartStarted = 0;
static volatile bool cameraApRebuilding = false;
static volatile uint32_t cameraApRecoveries = 0;
static constexpr uint32_t CAMERA_AP_RECOVER = UINT32_MAX;
static constexpr uint32_t CAMERA_AP_RESET_MARK = 0x51524150;
static RTC_NOINIT_ATTR uint32_t cameraApResetMark;
static bool cameraApWatchReboot = false;

static void noteCameraApContact() {
  if (!cameraApRebuilding) __atomic_store_n(&cameraApRestartStarted, 0, __ATOMIC_RELEASE);
}

class CameraChangeDeadline {
 public:
  CameraChangeDeadline() { cameraChangeStartedMs = millis() | 1U; }
  ~CameraChangeDeadline() { cameraChangeStartedMs = 0; }
};""")
    once("  camera_config_t config;", "  camera_config_t config = {};")
    once('''  // 恢复摄像头配置（翻转、镜像、图像质量、分辨率）
  preferences.begin("camera", false);
  bool rotate = preferences.getBool("rotate", 0);
  bool mirror = preferences.getBool("mirror", 0);
  int quality = preferences.getInt("quality", 10);
  int framesize = (cameraFramesizeOverride >= 0)
                    ? cameraFramesizeOverride
                    : preferences.getInt("framesize", 8);
  preferences.end();''', '''  // 摄像头任务有自己的 NVS 句柄，避免并行 HTTP 请求切换同一个 Preferences 对象。
  Preferences settings;
  settings.begin("camera", true);
  bool rotate = settings.getBool("rotate", 0);
  bool mirror = settings.getBool("mirror", 0);
  int quality = settings.getInt("quality", 10);
  int framesize = (cameraFramesizeOverride >= 0)
                    ? cameraFramesizeOverride
                    : settings.getInt("framesize", 8);
  settings.end();''')
    once('    s->set_framesize(s, (framesize_t)framesize);\n  }', '  }\n  cameraActiveFramesize = framesize;')
    start = text.index("void handleFrameJpeg() {")
    end = text.index("\nvoid handleRoot()", start)
    text = text[:start] + '''void handleFrameJpeg() {
  ++frameRequests;
  uint8_t *jpeg = nullptr;
  size_t size = 0;
  {
    MutexGuard camera(cameraOperationMutex);
    if (!camera || cameraStarting || streamStopRequested || !cameraOn ||
        cameraSwitchState == CameraSwitchState::Pending) {
      server.send(503, "text/plain", "Camera unavailable");
      return;
    }
    {
      MutexGuard capture(cameraFrameMutex, pdMS_TO_TICKS(100));
      camera_fb_t *fb = capture ? esp_camera_fb_get() : nullptr;
      if (fb) {
        updateLatestJpegBuffer(fb);
        esp_camera_fb_return(fb);
      }
    }
    MutexGuard cache(jpegMutex, pdMS_TO_TICKS(100));
    if (cache && latestJpegSize) {
      size = latestJpegSize;
      jpeg = static_cast<uint8_t *>(ps_malloc(size));
      if (jpeg) memcpy(jpeg, latestJpegBuffer, size);
    }
  }
  if (!jpeg) {
    server.send(503, "text/plain", "No frame available");
    return;
  }
  server.sendHeader("Cache-Control", "no-store, no-cache, must-revalidate");
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.setContentLength(size);
  server.send(200, "image/jpeg", "");
  if (server.client().write(jpeg, size) == size) {
    ++frameServed;
    lastFrameMs = millis();
  }
  free(jpeg);
}
''' + text[end:]
    start = text.index("// 前向声明：分辨率安全切换")
    end = text.index("// 摄像头后台启动任务", start)
    text = text[:start] + r'''bool cameraInitialized = false;

static void persistCameraFramesize(int fs) {
  Preferences settings;
  if (settings.begin("camera", false)) settings.putInt("framesize", fs);
}

// 调用方持有 cameraOperationMutex。MJPEG 任务通过停止标志和连接表排空。
bool applyCameraFramesizeSafe(int fs, bool restoreFocus) {
  if (!cameraOn || videoRecording) return false;
  fs = constrain(fs, 0, 13);
  const int previous = cameraActiveFramesize;
  if (previous == fs) {
    lastFramesizeSwitchMs = 0;
    return true;
  }
  CameraChangeDeadline deadline;
  const uint32_t started = millis();
  streamStopRequested = true;
  cameraRebuilding = true;
  if (!waitForStreamClientsToExit(1500)) {
    logPrint("[CAMERA] framesize switch aborted: stream still active");
    cameraRebuilding = false;
    streamStopRequested = false;
    return false;
  }

  logPrintf("[CAMERA] rebuilding framesize %d -> %d", previous, fs);
  const esp_err_t deinit = esp_camera_deinit();
  cameraInitialized = false;
  cameraActiveFramesize = -1;
  ov5640AfReady = false;
  ov5640AfTriedInit = false;
  cameraDeinitFailed = deinit != ESP_OK;
  cameraFramesizeOverride = fs;
  delay(120);
  bool ok = initCamera();
  if (!ok) {
    // 请求的新分辨率失败时恢复上一次可用的配置，坏配置不写入 NVS。
    setCameraPower(false);
    delay(120);
    setCameraPower(true);
    delay(300);
    cameraFramesizeOverride = previous >= 0 ? previous : 11;
    ok = initCamera();
  }
  cameraFramesizeOverride = -1;
  {
    MutexGuard cache(jpegMutex, portMAX_DELAY);
    if (cache) {
      latestJpegSize = 0;
      latestJpegMs = 0;
    }
  }
  cameraOn = ok;
  cameraInitialized = ok;
  if (!ok) setCameraPower(false);
  if (ok && cameraActiveFramesize == fs && !cameraFramesizeTemporary) {
    persistCameraFramesize(fs);
  }
  cameraRebuilding = false;
  streamStopRequested = !ok;
  lastFramesizeSwitchMs = millis() - started;
  logPrintf("[CAMERA] framesize=%d video ready in %lums", (int)cameraActiveFramesize,
            (unsigned long)lastFramesizeSwitchMs);
  if (ok && restoreFocus && HAS_OV5640_AF_LIB) OV5640_InitAutoFocus(false);
  return ok && cameraActiveFramesize == fs;
}

static void recoverCameraAccessPoint() {
  if (!__atomic_load_n(&cameraApRestartStarted, __ATOMIC_ACQUIRE)) return;
  cameraApRebuilding = true;
  streamCleanupRequested = true;
  const bool stopped = WiFi.mode(WIFI_OFF);
  delay(300);
  const bool started = WiFi.softAP(ap_ssid, ap_password);
  if (started) {
    ++cameraApRecoveries;
    WiFi.setSleep(false);
    WiFi.setTxPower(static_cast<wifi_power_t>(wifiTxPowerDbm * 4));
  }
  cameraApRebuilding = false;
  logPrintf("[WIFI] camera switch AP recovery: stopped=%d started=%d", stopped, started);
}

static void configureFramesizeTask(void *) {
  for (;;) {
    uint32_t fs = 0;
    if (xTaskNotifyWait(0, UINT32_MAX, &fs, portMAX_DELAY) != pdTRUE) continue;
    if (fs == CAMERA_AP_RECOVER) {
      recoverCameraAccessPoint();
      continue;
    }
    MutexGuard camera(cameraOperationMutex, portMAX_DELAY);
    const bool switched = camera && applyCameraFramesizeSafe(static_cast<int>(fs), false);
    if (camera && cameraSwitchWatchAp && cameraOn) {
      __atomic_store_n(&cameraApWatchStarted, millis() | 1U, __ATOMIC_RELEASE);
    }
    cameraSwitchState = switched ? CameraSwitchState::Ready : CameraSwitchState::Failed;
    // 状态先报告视频已就绪，APP 可立即接流；传感器操作仍串行到 AF 完成。
    if (camera && cameraOn && !ov5640AfReady && HAS_OV5640_AF_LIB) {
      CameraChangeDeadline deadline;
      OV5640_InitAutoFocus(false);
    }
  }
}

void handleCameraConfig() {
  noteCameraApContact();
  const bool setFramesize = server.hasArg("framesize");
  const bool setRotate = server.hasArg("rotate");
  const bool setMirror = server.hasArg("mirror");
  const bool setQuality = server.hasArg("quality");
  const bool setFps = server.hasArg("streamfps");
  const bool write = setFramesize || setRotate || setMirror || setQuality || setFps;
  if (!write) {
    Preferences settings;
    settings.begin("camera", true);
    String json = "{\"rotate\":" + String(settings.getBool("rotate", false) ? 1 : 0)
        + ",\"mirror\":" + String(settings.getBool("mirror", false) ? 1 : 0)
        + ",\"quality\":" + String(settings.getInt("quality", 10))
        + ",\"framesize\":" + String(cameraOn && cameraActiveFramesize >= 0
              ? cameraActiveFramesize : settings.getInt("framesize", 8))
        + ",\"streamfps\":" + String(cameraStreamFpsCap) + "}";
    server.send(200, "application/json", json);
    return;
  }

  MutexGuard camera(cameraOperationMutex);
  if (!camera || cameraStarting || photoInProgress ||
      cameraSwitchState == CameraSwitchState::Pending) {
    server.send(409, "text/plain", "CAMERA_BUSY");
    return;
  }
  if (setFramesize && (videoRecording || videoStartRequest)) {
    server.send(409, "text/plain", "VIDEO_RECORDING");
    return;
  }

  Camera_NoteActivity();
  const int fs = setFramesize ? constrain(server.arg("framesize").toInt(), 0, 13) : -1;
  sensor_t *sensor = cameraOn ? esp_camera_sensor_get() : nullptr;
  {
    Preferences settings;
    settings.begin("camera", false);
    if (setRotate) {
      const bool rotate = server.arg("rotate").toInt() != 0;
      if (sensor) sensor->set_vflip(sensor, rotate);
      settings.putBool("rotate", rotate);
    }
    if (setMirror) {
      const bool mirror = server.arg("mirror").toInt() != 0;
      if (sensor) sensor->set_hmirror(sensor, mirror);
      settings.putBool("mirror", mirror);
    }
    if (setQuality) {
      const int quality = constrain(server.arg("quality").toInt(), 0, 63);
      const int previousQuality = settings.getInt("quality", 10);
      if (sensor && sensor->status.quality != quality && sensor->set_quality(sensor, quality) != 0) {
        server.send(503, "text/plain", "QUALITY_APPLY_FAILED");
        return;
      }
      if (quality != previousQuality) {
        if (settings.putInt("quality", quality) != sizeof(int32_t)) {
          if (sensor) sensor->set_quality(sensor, previousQuality);
          server.send(500, "text/plain", "QUALITY_SAVE_FAILED");
          return;
        }
        pendingQualityLog = quality;
        qualityLogDueMs = millis() + 250;
      }
    }
    if (setFps) {
      cameraStreamFpsCap = constrain(server.arg("streamfps").toInt(), 0, 30);
      settings.putInt("streamfps", cameraStreamFpsCap);
    }
    if (setFramesize && !cameraOn) settings.putInt("framesize", fs);
  }

  if (!setFramesize || !cameraOn || fs == cameraActiveFramesize) {
    server.send(200, "text/plain", "OK");
    return;
  }
  if (server.arg("async") == "1") {
    __atomic_store_n(&cameraApWatchStarted, 0, __ATOMIC_RELEASE);
    cameraSwitchWatchAp = server.arg("watch_ap") == "1";
    cameraSwitchState = CameraSwitchState::Pending;
    const uint32_t id = ++cameraSwitchId;
    if (!cameraConfigTaskHandle ||
        xTaskNotify(cameraConfigTaskHandle, static_cast<uint32_t>(fs), eSetValueWithoutOverwrite) != pdPASS) {
      cameraSwitchState = CameraSwitchState::Failed;
      server.send(503, "text/plain", "CAMERA_TASK_FAILED");
      return;
    }
    server.send(202, "application/json", "{\"switch_id\":" + String(id) + "}");
    return;
  }
  __atomic_store_n(&cameraApWatchStarted, 0, __ATOMIC_RELEASE);
  if (!applyCameraFramesizeSafe(fs)) {
    server.send(409, "text/plain", "FRAMESIZE_SWITCH_FAILED");
    return;
  }
  server.send(200, "text/plain", "OK framesize=" + String(fs) + " switch_ms=" +
              String(lastFramesizeSwitchMs));
}

''' + text[end:]
    once('  logPrint("[Camera] async start task begin");', '''  {
  MutexGuard camera(cameraOperationMutex, portMAX_DELAY);
  logPrint("[Camera] async start task begin");''')
    once("  cameraStartTaskHandle = NULL;\n  vTaskDelete(NULL);", "  cameraStartTaskHandle = NULL;\n  }\n  vTaskDelete(NULL);")
    # 启动任务作用域退出后才 vTaskDelete，否则互斥锁的析构函数不会执行。
    start = text.index("  MutexGuard camera(cameraOperationMutex, portMAX_DELAY);\n  logPrint")
    end = text.index("\n  }\n  vTaskDelete(NULL);", start)
    body = text[start:end]
    text = text[:start] + "\n".join("  " + line if line else "" for line in body.split("\n")) + text[end:]
    once('  state.toLowerCase();\n\n  if (state == "on") {', '''  state.toLowerCase();
  MutexGuard camera(cameraOperationMutex);
  if (!camera || photoInProgress || cameraSwitchState == CameraSwitchState::Pending) {
    server.send(409, "text/plain", "CAMERA_BUSY");
    return;
  }

  if (state == "on") {''')
    once('    logPrint("[Camera] camera off requested");',
         '    CameraChangeDeadline deadline;\n    logPrint("[Camera] camera off requested");')
    once('    logPrint("[Camera] camera stopped (sensor power-down + deinit)");',
         '''    cameraInitialized = false;
    cameraActiveFramesize = -1;
    {
      MutexGuard cache(jpegMutex, portMAX_DELAY);
      if (cache) {
        latestJpegSize = 0;
        latestJpegMs = 0;
      }
    }
    logPrint("[Camera] camera stopped (sensor power-down + deinit)");''')
    once('  if (cameraStarting) {\n    server.send(200, "text/plain", "starting");', '  if (cameraStarting && !cameraOn) {\n    server.send(200, "text/plain", "starting");')
    for handler in ("handlePhotoCapture", "handleVideoStart"):
        old = f"void {handler}() {{\n"
        once(old, old + '''  MutexGuard camera(cameraOperationMutex);
  if (!camera || cameraStarting || cameraSwitchState == CameraSwitchState::Pending) {
    server.send(409, "text/plain", "CAMERA_BUSY");
    return;
  }
''')
    once("void handleVideoStop() {\n", """void handleVideoStop() {
  MutexGuard camera(cameraOperationMutex, pdMS_TO_TICKS(150));
  if (!camera) {
    server.send(409, "text/plain", "CAMERA_BUSY");
    return;
  }
""")
    once("    Video_UpdateRecording();\n\n    if (photoRequest) {", """    if (videoRecording || photoRequest || videoStartRequest) {
    MutexGuard camera(cameraOperationMutex);
    if (camera && !cameraStarting && cameraSwitchState != CameraSwitchState::Pending) {
    Video_UpdateRecording();

    if (photoRequest) {""")
    start = text.index("    MutexGuard camera(cameraOperationMutex);\n    if (camera && !cameraStarting")
    end = text.index("    vTaskDelay(pdMS_TO_TICKS(5));", start)
    body = text[start:end].splitlines()
    text = (text[:start] + "  " + body[0] + "\n  " + body[1] + "\n"
            + "\n".join("    " + line if line else "" for line in body[2:])
            + "\n      }\n    }\n" + text[end:])
    once("  // 9. 摄像头\n  if (!cameraOn) {", """  // 9. 摄像头
  MutexGuard camera(cameraOperationMutex);
  if (!camera || cameraStarting || cameraSwitchState == CameraSwitchState::Pending) {
    addItem("摄像头", true, "切换中（已跳过）");
  } else if (!cameraOn) {""")
    once('''  if (cmd != "status") {
    Camera_NoteActivity();
  }

  bool ok = true;''', r'''  MutexGuard camera(cameraOperationMutex);
  if (!camera || cameraStarting || cameraSwitchState == CameraSwitchState::Pending) {
    const bool reading = cmd == "status";
    server.send(reading ? 200 : 409, "application/json",
                "{\"ok\":" + String(reading ? "true" : "false") + ",\"busy\":true,\"camera_on\":" +
                String(cameraOn ? "true" : "false") + ",\"message\":\"CAMERA_BUSY\"}");
    return;
  }
  if (cmd != "status") Camera_NoteActivity();

  bool ok = true;''')
    start = text.index("  int fw = -2;\n\n  if (cmd == \"status\") {")
    end = text.index('  String json = "{";', start)
    text = text[:start] + '''  const int fw = (cmd == "status" && activeStreamClients == 0)
      ? OV5640_ReadFwStatus() : ov5640LastFwStatus;

''' + text[end:]
    once("  if (!cameraIdleShutdownEnabled) return;\n  if (!cameraOn || cameraStarting) return;", """  if (!cameraIdleShutdownEnabled) return;
  MutexGuard camera(cameraOperationMutex);
  if (!camera || !cameraOn || cameraStarting ||
      cameraSwitchState == CameraSwitchState::Pending) return;""")
    once("  waitForStreamClientsToExit(1200);   // 超时也继续往下走", """  if (!waitForStreamClientsToExit(1200)) {
    streamStopRequested = false;
    return;
  }""")
    once("  if (cameraOn || cameraStarting) return;\n\n  // 只在", """  if (cameraOn || cameraStarting || cameraSwitchState == CameraSwitchState::Pending) return;

  // 只在""")
    old_core = "      &cameraStartTaskHandle,\n      0\n"
    assert text.count(old_core) == 2, "[camera-start] 启动任务的两个创建入口发生变化"
    # cam_hal 在调用核分配中断。开机、网页控制和拍照的重建都在 Arduino loop 所在核执行。
    text = text.replace(old_core, "      &cameraStartTaskHandle,\n      1\n")
    once('  xTaskCreatePinnedToCore(mediaTask, "mediaTask", 8192, NULL, 0, &mediaTaskHandle, 0);',
         '  xTaskCreatePinnedToCore(mediaTask, "mediaTask", 8192, NULL, 0, &mediaTaskHandle, 1);')
    once("    Camera_AutoShutdown();", """    // 由独立任务监控，移除旧看门狗从另一任务强行 deinit 的竞态。
    const uint32_t started = cameraStarting ? cameraStartMs : cameraChangeStartedMs;
    if (started && static_cast<int32_t>(millis() - started) > 20000) {
      Serial.println("[CAMERA] transition timeout, restarting ESP32");
      ESP.restart();
    }
    uint32_t apWatch = __atomic_load_n(&cameraApWatchStarted, __ATOMIC_ACQUIRE);
    if (apWatch && static_cast<int32_t>(millis() - apWatch) > 7500 &&
        __atomic_compare_exchange_n(&cameraApWatchStarted, &apWatch, 0, false,
                                    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE) &&
        cameraOn && (!streamFrameCounter || millis() - streamLastFrameMs > 2500)) {
      // APP 已请求切换，但未确认收到最终状态，也没有客户端在正常接收视频。
      __atomic_store_n(&cameraApRestartStarted, millis() | 1U, __ATOMIC_RELEASE);
      if (cameraConfigTaskHandle) {
        xTaskNotify(cameraConfigTaskHandle, CAMERA_AP_RECOVER, eSetValueWithoutOverwrite);
      }
    }
    uint32_t restarted = __atomic_load_n(&cameraApRestartStarted, __ATOMIC_ACQUIRE);
    if (restarted && streamFrameCounter && millis() - streamLastFrameMs < 2500) {
      noteCameraApContact();
    } else if (restarted && static_cast<int32_t>(millis() - restarted) > 18000 &&
               __atomic_compare_exchange_n(&cameraApRestartStarted, &restarted, 0, false,
                                           __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
      // 即使热点重建卡在另一核心，独立监控任务也能执行最后一次恢复。
      cameraApResetMark = CAMERA_AP_RESET_MARK;
      Serial.println("[WIFI] AP unreachable after recovery, restarting ESP32");
      ESP.restart();
    }""")
    once("  checkCameraAutoStart();\n\n  server.handleClient();", """  checkCameraAutoStart();
  static uint32_t lastIdleCheck = 0;
  if (cameraIdleShutdownEnabled && millis() - lastIdleCheck >= 2000) {
    lastIdleCheck = millis();
    Camera_AutoShutdown();
  }

  server.handleClient();
  if (pendingQualityLog >= 0 && static_cast<int32_t>(millis() - qualityLogDueMs) >= 0) {
    logPrintf("图像质量设为 %d", pendingQualityLog);
    pendingQualityLog = -1;
  }""")
    start = text.index("  // 摄像头启动看门狗：")
    end = text.index("  // 推流看门狗", start)
    text = text[:start] + text[end:]
    once(r'''  json += "\"initialized\":" + String(cameraInitialized ? "true" : "false") + ",";''',
         r'''  json += "\"initialized\":" + String(cameraOn && cameraInitialized && !cameraRebuilding ? "true" : "false") + ",";''')
    once(r'''  json += "\"sensor_ok\":" + String(esp_camera_sensor_get() != NULL ? "true" : "false") + ",";''', r'''  json += "\"sensor_ok\":" + String(cameraOn && cameraInitialized && !cameraRebuilding ? "true" : "false") + ",";
  json += "\"framesize\":" + String(cameraOn && !cameraRebuilding ? cameraActiveFramesize : -1) + ",";
  json += "\"switch_id\":" + String(cameraSwitchId) + ",";
  json += "\"switch_state\":" + String(static_cast<int>(cameraSwitchState)) + ",";
  json += "\"ap_recoveries\":" + String(cameraApRecoveries) + ",";
  json += "\"ap_watch_reboot\":" + String(cameraApWatchReboot ? "true" : "false") + ",";
  json += "\"switch_ms\":" + String(lastFramesizeSwitchMs) + ",";''')
    once("void handleCamDiag() {", """void handleCamDiag() {
  noteCameraApContact();
  if (server.hasArg("ack_switch") && cameraSwitchState != CameraSwitchState::Pending &&
      strtoul(server.arg("ack_switch").c_str(), nullptr, 10) == cameraSwitchId) {
    __atomic_store_n(&cameraApWatchStarted, 0, __ATOMIC_RELEASE);
  }""")
    once("void handleVersion() {", "void handleVersion() {\n  noteCameraApContact();")
    once("  BootStats_Init(); ", """  BootStats_Init();
  cameraApWatchReboot = esp_reset_reason() == ESP_RST_SW && cameraApResetMark == CAMERA_AP_RESET_MARK;
  cameraApResetMark = 0;""")
    once("  jpegMutex = xSemaphoreCreateMutex();", "  jpegMutex = xSemaphoreCreateMutex();\n  cameraOperationMutex = xSemaphoreCreateMutex();")
    once('  earlyLogPrint("[Camera] standby mode, waiting for WiFi client");',
         '''  earlyLogPrint("[Camera] standby mode, waiting for WiFi client");
  // 开机预留工作栈，多路视频连接期间无需为每次切换临时分配大块堆内存。
  if (xTaskCreatePinnedToCore(configureFramesizeTask, "cameraConfig", 8192, nullptr,
                              1, &cameraConfigTaskHandle, 1) != pdPASS) {
    earlyLogPrint("[Camera] config task allocation failed");
  }''')
    return text
