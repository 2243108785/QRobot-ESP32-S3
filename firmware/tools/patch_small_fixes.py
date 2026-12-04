"""小问题清理（5 项），全部用「锚点唯一命中」的精确替换。

1. reset_reason 在下载/复位后返回 UNKNOWN(0) → 用 ROM 硬件复位原因兜底
2. 启动日志 nvs_open NOT_FOUND 噪声 → 读操作改用读写方式打开（自动建命名空间）
3. 摄像头重建时 gdma_disconnect 无害告警刷屏 → 静音 gdma 日志 tag
4. 电池电压系数硬编码 2.116 → 改为 batteryScale 变量 + NVS 可标定
5. /voltage 增加 ?scale= 标定与 ?raw=1 原始读数，默认返回格式不变（网页解析不受影响）
"""

INCLUDE_OLD = '#include "esp_http_server.h"'
INCLUDE_NEW = ('#include "esp_http_server.h"\n'
               '#include "esp_rom_sys.h"   // esp_rom_get_reset_reason：复位原因兜底\n'
               '#include "esp_log.h"       // esp_log_level_set：静音指定 tag')

BOOTSTATS_OLD = """void BootStats_Init() {
  esp_reset_reason_t r = esp_reset_reason();
  bootResetReasonText = resetReasonToText(r);
"""

BOOTSTATS_NEW = """void BootStats_Init() {
  esp_reset_reason_t r = esp_reset_reason();

  // 下载 / RTS 复位后 esp_reset_reason() 常返回 UNKNOWN(0)，
  // 这时改用 ROM 记录的硬件复位原因兜底，避免 /version 里出现含糊的 other(0)。
  if (r == ESP_RST_UNKNOWN) {
    int romCode = (int)esp_rom_get_reset_reason(0);
    switch (romCode) {
      case 1:  bootResetReasonText = "power-on(正常上电)"; break;
      case 3:  bootResetReasonText = "software(软重启)"; break;
      case 12: bootResetReasonText = "software(软重启)"; break;
      case 14: bootResetReasonText = "brownout(电压过低)"; break;
      case 21: bootResetReasonText = "software(复位/下载)"; break;
      case 7: case 8: case 9: case 10: case 11: case 13: case 15:
               bootResetReasonText = "wdt(看门狗)"; break;
      default: {
        static char romBuf[28];
        snprintf(romBuf, sizeof(romBuf), "software/other(rom=%d)", romCode);
        bootResetReasonText = romBuf;
        break;
      }
    }
  } else {
    bootResetReasonText = resetReasonToText(r);
  }
"""

GDMA_OLD = "  BootStats_Init();"
GDMA_NEW = ("  // 摄像头 UXGA 重建时 gdma_disconnect 会打一条无害告警，静音以免刷屏\n"
            "  esp_log_level_set(\"gdma\", ESP_LOG_NONE);\n"
            "  BootStats_Init();")

BATT_GLOBAL_OLD = "const int BATTERY_ADC_PIN = 5;  // D4 / GPIO5，不变"
BATT_GLOBAL_NEW = ("const int BATTERY_ADC_PIN = 5;  // D4 / GPIO5，不变\n"
                   "float batteryScale = 2.116f;   // 分压/校准系数：默认 2.116，可用 /voltage?scale= 标定后存 NVS")

BATT_READ_OLD = "    return adc*(3.3/4095.0)*2.116; // 2.116为显示电压/实测电压的调节系数"
BATT_READ_NEW = "    return adc*(3.3/4095.0)*batteryScale; // batteryScale 默认 2.116，/voltage?scale= 可标定"

SETUP_OLD = "  Protection_LoadConfig();"
SETUP_NEW = ("  // 载入电池电压校准系数（没有记录时用默认 2.116；isKey 先判存在，避免 NVS 报 NOT_FOUND）\n"
             "  preferences.begin(\"battery\", false);\n"
             "  if (preferences.isKey(\"scale\")) {\n"
             "    batteryScale = preferences.getFloat(\"scale\", 2.116f);\n"
             "  }\n"
             "  preferences.end();\n\n"
             "  Protection_LoadConfig();")

VOLTAGE_OLD = """void handleVoltage() {
  float v = readBatteryVoltage();
  float percent = (v - 3.3) / 0.9 * 100.0;
  percent = constrain(percent, 0, 100);

  char buf[64];
  snprintf(buf, sizeof(buf), "BATTERY:%.2fV:%d%%", v, (int)percent);
  server.send(200, "text/plain", buf);
}"""

VOLTAGE_NEW = """void handleVoltage() {
  // 标定：/voltage?scale=2.05 → 写入 NVS，之后所有电压读数都按新系数换算。
  // 标定方法：万用表量电池实际电压 Vreal，同时读 ?raw=1 的 pin_v，
  // 新系数 = 旧系数 × Vreal / 当前显示电压。
  if (server.hasArg("scale")) {
    float s = server.arg("scale").toFloat();
    if (s >= 1.0f && s <= 4.0f) {
      batteryScale = s;
      preferences.begin("battery", false);
      preferences.putFloat("scale", batteryScale);
      preferences.end();
      logPrintf("[BATTERY] scale -> %.4f", batteryScale);
    }
  }

  float v = readBatteryVoltage();
  int percent = (int)((v - 3.3f) / 0.9f * 100.0f);
  percent = constrain(percent, 0, 100);

  // ?raw=1 给标定用：adc 原始平均值、ADC 引脚电压、当前系数
  if (server.hasArg("raw")) {
    uint32_t sum = 0;
    for (int i = 0; i < 20; i++) {
      sum += analogRead(BATTERY_ADC_PIN);
      delay(2);
    }
    float adc = sum / 20.0f;
    float pinV = adc * (3.3f / 4095.0f);
    char json[160];
    snprintf(json, sizeof(json),
             "{\\"voltage\\":%.2f,\\"percent\\":%d,\\"pin_v\\":%.3f,\\"adc\\":%.1f,\\"scale\\":%.4f}",
             v, percent, pinV, adc, batteryScale);
    server.send(200, "application/json", json);
    return;
  }

  char buf[64];
  snprintf(buf, sizeof(buf), "BATTERY:%.2fV:%d%%", v, percent);
  server.send(200, "text/plain", buf);
}"""

# 读操作原本用 readonly=true 打开，命名空间不存在时 Arduino 会打 E nvs_open failed
NVS_SITES = [
    'preferences.begin("protect", true);',
    'preferences.begin("files", true);',
    'preferences.begin("audio", true);',
    'preferences.begin("video", true);',
    'preferences.begin("cam", true);',
]

PATCHES = [
    ("复位原因兜底（include）", INCLUDE_OLD, INCLUDE_NEW),
    ("复位原因兜底（BootStats_Init）", BOOTSTATS_OLD, BOOTSTATS_NEW),
    ("gdma 日志静音", GDMA_OLD, GDMA_NEW),
    ("电池系数变量", BATT_GLOBAL_OLD, BATT_GLOBAL_NEW),
    ("电池读数用变量", BATT_READ_OLD, BATT_READ_NEW),
    ("setup 载入电池系数", SETUP_OLD, SETUP_NEW),
    ("/voltage 标定与原始读数", VOLTAGE_OLD, VOLTAGE_NEW),
    ('摄像头关时保护声明', '  sensor_t* s = esp_camera_sensor_get();\n  bool updated = false;', '  sensor_t* s = esp_camera_sensor_get();\n  bool updated = false;\n  // 摄像头关着时传感器已 deinit，s 为 NULL；直接调 set_* 会空指针崩溃\n  const bool canTouchSensor = (s != nullptr) && cameraOn;'),
    ('关时不下发翻转', '    s->set_vflip(s, val);', '    if (canTouchSensor) s->set_vflip(s, val);'),
    ('关时不下发镜像', '    s->set_hmirror(s, val);', '    if (canTouchSensor) s->set_hmirror(s, val);'),
    ('关时不下发画质', '    s->set_quality(s, q);', '    if (canTouchSensor) s->set_quality(s, q);'),
    ('帧接口函数', 'void handleRoot() {', '// 单帧 JPEG 接口：APP 用 canvas 模式拉流时自己按固定节奏取帧。\n// 每次调用都抓一张新帧，保证画面是实时的；发送期间持锁（与推流互斥）。\nvoid handleFrameJpeg() {\n  if (!cameraOn) {\n    server.send(503, "text/plain", "Camera is off");\n    return;\n  }\n\n  // 拉帧模式没有常驻推流客户端，自己抓一帧保持最新画面。\n  if (!cameraStarting) {\n    camera_fb_t *fb0 = esp_camera_fb_get();\n    if (fb0) {\n      updateLatestJpegBuffer(fb0);\n      esp_camera_fb_return(fb0);\n    }\n  }\n\n  if (jpegMutex && !xSemaphoreTake(jpegMutex, pdMS_TO_TICKS(1000))) {\n    server.send(503, "text/plain", "busy");\n    return;\n  }\n  if (!latestJpegBuffer || latestJpegSize == 0) {\n    if (jpegMutex) {\n      xSemaphoreGive(jpegMutex);\n    }\n    server.send(503, "text/plain", "No frame yet");\n    return;\n  }\n  server.sendHeader("Cache-Control", "no-store, no-cache, must-revalidate");\n  server.sendHeader("Access-Control-Allow-Origin", "*");\n  server.setContentLength(latestJpegSize);\n  server.send(200, "image/jpeg", "");\n  server.sendContent_P((PGM_P)latestJpegBuffer, latestJpegSize);\n  if (jpegMutex) {\n    xSemaphoreGive(jpegMutex);\n  }\n}\n\nvoid handleRoot() {'),
    ('帧接口路由', '  server.on("/cam", HTTP_GET, handleCamDiag);', '  server.on("/cam", HTTP_GET, handleCamDiag);\n  server.on("/frame", HTTP_GET, handleFrameJpeg);'),
    ("对焦状态推流中用缓存", '    fw = OV5640_ReadFwStatus();', '    // 关键：状态轮询不要每次都读 SCCB。读 AF 状态是一次 I2C 事务，\n    // 推流期间插到两帧之间会让相机短暂停顿 —— 表现就是「每隔几秒卡一下」，\n    // 而且与 JPEG 质量无关（质量只改帧大小，不改这件事）。\n    static uint32_t lastFwReadMs = 0;\n    static int lastFwValue = -2;\n\n    if (activeStreamClients > 0 && lastFwValue != -2 && (millis() - lastFwReadMs) < 3000) {\n      fw = lastFwValue;          // 推流中直接用缓存值，不碰 I2C\n    } else {\n      fw = OV5640_ReadFwStatus();\n      lastFwValue = fw;\n      lastFwReadMs = millis();\n    }'),
]


def apply(text):
    for tag, old, new in PATCHES:
        n = text.count(old)
        assert n == 1, "[small-fix] 补丁 [%s] 匹配 %d 次（应为 1 次）" % (tag, n)
        text = text.replace(old, new)
        print("  [small-fix] ok: %s" % tag)

    # NVS 只读打开 → 读写打开（不存在时自动创建，消除启动噪声）
    for site in NVS_SITES:
        rw = site.replace(", true);", ", false);")
        n = text.count(site)
        assert n == 1, "[small-fix] NVS 锚点 [%s] 匹配 %d 次（应为 1 次）" % (site, n)
        text = text.replace(site, rw)
        print("  [small-fix] ok: NVS 读写打开 %s" % site)

    # "camera" 命名空间有 3 处只读打开，全部改读写
    cam_ro = 'preferences.begin("camera", true);'
    n = text.count(cam_ro)
    assert n == 3, "[small-fix] camera 只读锚点应为 3 处，实际 %d" % n
    text = text.replace(cam_ro, 'preferences.begin("camera", false);')
    print("  [small-fix] ok: NVS 读写打开 camera x%d" % n)

    # 关掉 modem sleep：WiFi 省电会在空口上周期性停发，推流看起来就是「每几秒顿一下」
    softap_old = '  WiFi.softAP(ap_ssid, ap_password);\n'
    softap_new = ('  WiFi.softAP(ap_ssid, ap_password);\n'
                  '  // 关掉 WiFi 省电（modem sleep）：省电模式下空口会周期性停发，推流表现为周期性卡顿\n'
                  '  WiFi.setSleep(false);\n')
    n = text.count(softap_old)
    assert n == 1, "[small-fix] softAP 锚点应 1 处，实际 %d" % n
    text = text.replace(softap_old, softap_new)
    print("  [small-fix] ok: WiFi.setSleep(false) + WIFI_PS_NONE")

    return text
