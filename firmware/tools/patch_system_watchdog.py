"""Recover locally when the QRobot control tasks or its AP stop working."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once('#include "esp_timer.h"\n', '#include "esp_timer.h"\n'
         '#include "esp_task_wdt.h"\n#include "esp_wifi.h"\n#include "esp_netif.h"\n')
    once('WebServer server(80);', r'''static uint32_t httpProgressMs = 0;
static uint32_t websocketProgressMs = 0;
static bool watchdogMotorEnrolled = false;
static bool watchdogSupervisorEnrolled = false;
static bool accessPointHealthArmed = false;
static bool apHealthRecoveryPending = false;

enum class WatchdogReset : uint32_t {
  Http = 0x518D0121,
  WebSocket = 0x518D0122,
  Camera = 0x518D0123,
  AccessPoint = 0x518D0124,
};

static RTC_NOINIT_ATTR uint32_t watchdogResetMark;
static bool apAlreadyRebooted = false;

static void markProgress(uint32_t &heartbeat) {
  __atomic_store_n(&heartbeat, millis() | 1U, __ATOMIC_RELAXED);
}

static bool progressExpired(uint32_t &heartbeat, uint32_t now, uint32_t timeout) {
  const uint32_t last = __atomic_load_n(&heartbeat, __ATOMIC_RELAXED);
  return last && static_cast<int32_t>(now - last) >= static_cast<int32_t>(timeout);
}

static const char *watchdogResetText() {
  switch (static_cast<WatchdogReset>(watchdogResetMark)) {
    case WatchdogReset::Http: return "watchdog-http";
    case WatchdogReset::WebSocket: return "watchdog-websocket";
    case WatchdogReset::Camera: return "watchdog-camera";
    case WatchdogReset::AccessPoint: return "watchdog-ap";
  }
  return nullptr;
}

static void restartForWatchdog(WatchdogReset cause) {
  watchdogResetMark = static_cast<uint32_t>(cause);
  ESP.restart();
}

static bool sendDownloadBytes(int fd, const uint8_t *data, size_t length,
                              uint32_t *heartbeat = nullptr);

class ControlHttpServer final : public WebServer {
 public:
  using WebServer::WebServer;

  bool sendBytes(const uint8_t *data, size_t length) {
    if (sendDownloadBytes(_currentClient.fd(), data, length, &httpProgressMs)) return true;
    _currentClient.stop();
    return false;
  }

 protected:
  size_t _currentClientWrite(const char *data, size_t length) override {
    return sendBytes(reinterpret_cast<const uint8_t *>(data), length) ? length : 0;
  }
};

ControlHttpServer server(80);''')

    once('  preferences.begin("boot", false);', r'''  const char *watchdogCause = nullptr;
  if (r == ESP_RST_SW || r == ESP_RST_TASK_WDT) {
    watchdogCause = watchdogResetText();
    apAlreadyRebooted = watchdogResetMark == static_cast<uint32_t>(WatchdogReset::AccessPoint);
  }
  watchdogResetMark = 0;
  if (watchdogCause) bootResetReasonText = watchdogCause;

  preferences.begin("boot", false);''')
    once('  const bool abnormal = (r == ESP_RST_PANIC', '  const bool abnormal = (watchdogCause || r == ESP_RST_PANIC')
    once(r'''  json += "\"last_crash\":\"" + bootLastCrashReason + "\"";''', r'''  json += "\"last_crash\":\"" + bootLastCrashReason + "\",";
  json += "\"watchdog_supervisor\":" + String(__atomic_load_n(&watchdogSupervisorEnrolled, __ATOMIC_ACQUIRE) ? "true" : "false") + ",";
  json += "\"watchdog_motor\":" + String(__atomic_load_n(&watchdogMotorEnrolled, __ATOMIC_ACQUIRE) ? "true" : "false");''')

    once('void handleSDFile() {', r'''static void sendControlFile(File &file, const String &contentType) {
  server.setContentLength(file.size());
  server.send(200, contentType, "");
  uint8_t buffer[1360];
  while (file.available()) {
    const size_t length = file.read(buffer, sizeof(buffer));
    if (!length || length > sizeof(buffer) || !server.sendBytes(buffer, length)) break;
    delay(1);
  }
}

void handleSDFile() {''')
    once('  server.streamFile(file, contentType);', '  sendControlFile(file, contentType);')
    once('  server.streamFile(file, "text/html");', '  sendControlFile(file, "text/html");')
    once('  server.on("/", handleRoot);', '  server.on("/", handleRoot);\n  server.on("/index.html", handleRoot);')
    once('''    text += "\\n";
    file = dir.openNextFile();''', r'''    text += "\n";
    markProgress(httpProgressMs);
    file = dir.openNextFile();''')

    start = text.index('void streamFileChunked(File &file,')
    end = text.index('\nvoid handleSDExport()', start)
    once(text[start:end], r'''void streamFileChunked(File &file, const char *contentType, const char *downloadName) {
  MutexGuard sd(sdMutex, pdMS_TO_TICKS(500));
  if (sdMutex && !sd) {
    server.send(503, "text/plain", "SD_BUSY");
    return;
  }
  server.sendHeader("Content-Disposition", String("attachment; filename=\"") + downloadName + "\"");
  sendControlFile(file, contentType);
  file.close();
}
''')
    once('''    } else {
      if (SD.remove(path)) {
        deletedCount++;
      }
    }

    file = dir.openNextFile();''', '''    } else {
      if (SD.remove(path)) {
        deletedCount++;
      }
    }

    markProgress(httpProgressMs);
    file = dir.openNextFile();''')
    once('''  if (server.client().write(jpeg, size) == size) {
    ++frameServed;
    lastFrameMs = millis();
  }''', '''  if (server.sendBytes(jpeg, size)) {
    ++frameServed;
    lastFrameMs = millis();
  }''')

    once('''static void recoverCameraAccessPoint() {
  if (!__atomic_load_n(&cameraApRestartStarted, __ATOMIC_ACQUIRE)) return;
  cameraApRebuilding = true;
  streamCleanupRequested = true;''', '''static bool restartAccessPoint(bool &stopped) {
  streamCleanupRequested = true;''')
    once('  const bool stopped = WiFi.mode(WIFI_OFF);', '  stopped = WiFi.mode(WIFI_OFF);')
    once('''    ++cameraApRecoveries;
    WiFi.setSleep(false);
    WiFi.setTxPower(static_cast<wifi_power_t>(wifiTxPowerDbm * 4));
  }
  cameraApRebuilding = false;''', '''    WiFi.setSleep(false);
    WiFi.setTxPower(static_cast<wifi_power_t>(wifiTxPowerDbm * 4));
  }
  return started;
}

static void recoverCameraAccessPoint() {
  if (!__atomic_load_n(&cameraApRestartStarted, __ATOMIC_ACQUIRE)) return;
  cameraApRebuilding = true;
  bool stopped = false;
  const bool started = restartAccessPoint(stopped);
  if (started) ++cameraApRecoveries;
  cameraApRebuilding = false;''')
    once('''static void configureFramesizeTask(void *) {''', '''static constexpr uint32_t CAMERA_AP_HEALTH_RECOVER = UINT32_MAX - 2;

static void configureFramesizeTask(void *) {''')
    once('''    if (fs == CAMERA_AP_RECOVER) {''', '''    if (fs == CAMERA_AP_HEALTH_RECOVER) {
      bool stopped = false;
      const bool started = restartAccessPoint(stopped);
      __atomic_store_n(&apHealthRecoveryPending, false, __ATOMIC_RELEASE);
      logPrintf("[WIFI] watchdog AP recovery: stopped=%d started=%d", stopped, started);
      continue;
    }
    if (fs == CAMERA_AP_RECOVER) {''')

    once('''void motorTask(void *parameter) {
  while (true) {
    processMotorCommand();
    Motor_UpdateRamp();      // 软启动斜坡（只削启动冲击，不做任何错峰）''', '''void motorTask(void *parameter) {
  const bool watched = esp_task_wdt_add(nullptr) == ESP_OK;
  __atomic_store_n(&watchdogMotorEnrolled, watched, __ATOMIC_RELEASE);
  uint32_t lastFeed = millis();
  while (true) {
    processMotorCommand();
    Motor_UpdateRamp();      // 软启动斜坡（只削启动冲击，不做任何错峰）
    const uint32_t now = millis();
    if (watched && now - lastFeed >= 100) {
      esp_task_wdt_reset();
      lastFeed = now;
    }''')
    once('static bool sendDownloadBytes(int fd, const uint8_t *data, size_t length) {', '''static bool sendDownloadBytes(int fd, const uint8_t *data, size_t length,
                              uint32_t *heartbeat) {''')
    once('''      lastProgress = millis();
      data += written;''', '''      lastProgress = millis();
      if (heartbeat) markProgress(*heartbeat);
      data += written;''')
    once('''    webSocket.sendPendingLogs();
    vTaskDelay''', '''    webSocket.sendPendingLogs();
    markProgress(websocketProgressMs);
    vTaskDelay''')

    once('''void cameraIdleTask(void *parameter)
{
  while(true)
  {''', r'''static void superviseAccessPoint(uint32_t now) {
  static uint32_t unhealthySince = 0;
  static uint32_t healthySince = 0;
  static uint32_t lastRecoveryAttempt = 0;
  if (!__atomic_load_n(&accessPointHealthArmed, __ATOMIC_ACQUIRE)) return;

  // Wi-Fi driver calls may block. Track the recovery worker from this task.
  if (__atomic_load_n(&apHealthRecoveryPending, __ATOMIC_ACQUIRE)) {
    if (static_cast<int32_t>(now - unhealthySince) >= 20000 && !apAlreadyRebooted) {
      restartForWatchdog(WatchdogReset::AccessPoint);
    }
    return;
  }
  if (__atomic_load_n(&cameraApWatchStarted, __ATOMIC_ACQUIRE) ||
      __atomic_load_n(&cameraApRestartStarted, __ATOMIC_ACQUIRE) || cameraApRebuilding) {
    unhealthySince = 0;
    healthySince = 0;
    return;
  }

  wifi_mode_t mode = WIFI_MODE_NULL;
  esp_netif_t *ap = esp_netif_get_handle_from_ifkey("WIFI_AP_DEF");
  esp_netif_ip_info_t ip{};
  esp_netif_dhcp_status_t dhcp;
  const bool ready = esp_wifi_get_mode(&mode) == ESP_OK && (mode & WIFI_MODE_AP) &&
                     ap && esp_netif_is_netif_up(ap) &&
                     esp_netif_get_ip_info(ap, &ip) == ESP_OK && ip.ip.addr != 0 &&
                     esp_netif_dhcps_get_status(ap, &dhcp) == ESP_OK &&
                     dhcp == ESP_NETIF_DHCP_STARTED;
  if (ready) {
    unhealthySince = 0;
    if (!healthySince) healthySince = now | 1U;
    if (static_cast<int32_t>(now - healthySince) >= 30000) {
      lastRecoveryAttempt = 0;
      apAlreadyRebooted = false;
    }
    return;
  }

  healthySince = 0;
  if (!unhealthySince) unhealthySince = now | 1U;
  const int32_t elapsed = static_cast<int32_t>(now - unhealthySince);
  if (elapsed >= 8000 && (!lastRecoveryAttempt || now - lastRecoveryAttempt >= 60000)) {
    lastRecoveryAttempt = now;
    __atomic_store_n(&apHealthRecoveryPending, true, __ATOMIC_RELEASE);
    if (!cameraConfigTaskHandle ||
        xTaskNotify(cameraConfigTaskHandle, CAMERA_AP_HEALTH_RECOVER, eSetValueWithoutOverwrite) != pdPASS) {
      __atomic_store_n(&apHealthRecoveryPending, false, __ATOMIC_RELEASE);
    }
  }
  if (elapsed >= 20000 && !apAlreadyRebooted) restartForWatchdog(WatchdogReset::AccessPoint);
}

void cameraIdleTask(void *parameter)
{
  const bool watched = esp_task_wdt_add(nullptr) == ESP_OK;
  __atomic_store_n(&watchdogSupervisorEnrolled, watched, __ATOMIC_RELEASE);
  while(true)
  {
    const uint32_t now = millis();
    if (progressExpired(httpProgressMs, now, 45000)) restartForWatchdog(WatchdogReset::Http);
    if (progressExpired(websocketProgressMs, now, 30000)) restartForWatchdog(WatchdogReset::WebSocket);
    superviseAccessPoint(now);''')
    once('''      Serial.println("[CAMERA] transition timeout, restarting ESP32");
      ESP.restart();''', '''      restartForWatchdog(WatchdogReset::Camera);''')
    once('''    vTaskDelay(pdMS_TO_TICKS(2000));
  }
}


void checkCameraAutoStart()''', '''    if (watched) esp_task_wdt_reset();
    vTaskDelay(pdMS_TO_TICKS(2000));
  }
}


void checkCameraAutoStart()''')

    start = text.index('  xTaskCreatePinnedToCore(\n    cameraIdleTask,')
    end = text.index('  );\n', start) + len('  );\n')
    once(text[start:end], '')
    once('''  Serial.begin(115200);
  logMutex''', '''  Serial.begin(115200);
  markProgress(httpProgressMs);
  if (xTaskCreatePinnedToCore(cameraIdleTask, "cameraIdleTask", 4096, nullptr,
                              1, &cameraIdleTaskHandle, 0) != pdPASS) {
    Serial.println("[WATCHDOG] supervisor allocation failed");
  }
  logMutex''')
    once('''  xTaskCreatePinnedToCore(
    webSocketTask''', '''  markProgress(websocketProgressMs);
  xTaskCreatePinnedToCore(
    webSocketTask''')
    once('''    earlyLogPrint("[Camera] config task allocation failed");
  }''', '''    earlyLogPrint("[Camera] config task allocation failed");
  }
  __atomic_store_n(&accessPointHealthArmed, true, __ATOMIC_RELEASE);''')
    once('void loop() {\n  if (manualRestartPending)', 'void loop() {\n  markProgress(httpProgressMs);\n  if (manualRestartPending)')
    return text
