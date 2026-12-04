"""Operate an always-powered OV5640 with its external PWDN wire removed."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once("const int CAM_PWDN = 44;        // D7 / GPIO44，原 GPIO42\n", "")
    once('''void setCameraPower(bool on) {
  pinMode(CAM_PWDN, OUTPUT);
  digitalWrite(CAM_PWDN, on ? LOW : HIGH);
}

''', "")
    start = text.index("// 606 的摄像头 SCCB 走 GPIO40")
    end = text.index("bool initCamera() {", start)
    text = text[:start] + '''// 摄像头 SCCB 总线只主动拉低，释放时由板上拉升。
static bool waitCameraClockHigh() {
  const uint32_t started = micros();
  while (digitalRead(39) == LOW) {
    if (micros() - started >= 2000) return false;
    delayMicroseconds(6);
  }
  return true;
}

static bool cameraBusRecover() {
  constexpr int sda = 40;
  constexpr int scl = 39;
  digitalWrite(sda, HIGH);
  digitalWrite(scl, HIGH);
  pinMode(sda, OUTPUT_OPEN_DRAIN);
  pinMode(scl, OUTPUT_OPEN_DRAIN);
  bool clockReleased = waitCameraClockHigh();
  if (clockReleased && digitalRead(sda) == LOW) {
    for (int i = 0; i < 9 && clockReleased && digitalRead(sda) == LOW; ++i) {
      digitalWrite(scl, LOW);
      delayMicroseconds(6);
      digitalWrite(scl, HIGH);
      clockReleased = waitCameraClockHigh();
      delayMicroseconds(6);
    }
    if (clockReleased) {
      // SCL 拉高并实际释放之后，再释放 SDA 形成 STOP。
      digitalWrite(scl, LOW);
      digitalWrite(sda, LOW);
      delayMicroseconds(6);
      digitalWrite(scl, HIGH);
      clockReleased = waitCameraClockHigh();
      delayMicroseconds(6);
      digitalWrite(sda, HIGH);
      delayMicroseconds(6);
    }
  }
  pinMode(sda, INPUT_PULLUP);
  pinMode(scl, INPUT_PULLUP);
  return clockReleased && digitalRead(sda) == HIGH;
}

static void cameraSoftwareStandby() {
  sensor_t *sensor = esp_camera_sensor_get();
  if (sensor && sensor->id.PID == OV5640_PID &&
      sensor->set_reg(sensor, 0x3008, 0x40, 0x40) != 0) {
    logPrint("[CAMERA] OV5640 software standby failed");
  }
}

''' + text[end:]
    start = text.index("  // 重新上电时先确认传感器在 SCCB 上应答")
    end = text.index("  camera_config_t config = {};", start)
    text = text[:start] + text[end:]
    once("  config.pin_pwdn = CAM_PWDN; // 摄像头 PWDN/电源控制已迁移到 D7 / GPIO44",
         "  config.pin_pwdn = -1; // 摄像头常供电，D7 未接到摄像头。")
    once('''  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {''', '''  // 让驱动先启动 XCLK，再探测处于软件待机的传感器。
  esp_err_t err = esp_camera_init(&config);
  if ((err == ESP_ERR_NOT_FOUND || err == ESP_ERR_TIMEOUT) && cameraBusRecover()) {
    delay(30);
    err = esp_camera_init(&config);
  }
  if (err != ESP_OK) {''')
    once("  cameraEverInited = true;\n", "")
    once('''  logPrintf("[CAMERA] rebuilding framesize %d -> %d", previous, fs);
  const esp_err_t deinit''', '''  logPrintf("[CAMERA] rebuilding framesize %d -> %d", previous, fs);
  cameraSoftwareStandby();
  const esp_err_t deinit''')
    once('''    setCameraPower(false);
    delay(120);
    setCameraPower(true);
    delay(300);
    cameraFramesizeOverride''', '''    cameraFramesizeOverride''')
    once("  if (!ok) setCameraPower(false);\n", "")
    once('''    setCameraPower(true);
    vTaskDelay(pdMS_TO_TICKS(300)); // 掉电后重新上电：等传感器/AF 稳压稳定（150ms 偏短）

''', "")
    once('''      setCameraPower(false);

      ov5640AfReady''', '''
      ov5640AfReady''')
    start = text.index('    // 先让传感器进入"软件掉电"（0x3008 bit6）')
    end = text.index("    esp_err_t err = esp_camera_deinit();", start)
    text = text[:start] + "    cameraSoftwareStandby();\n\n" + text[end:]
    once('''    // 关键：无论 deinit 是否成功都必须断电。
    // 原实现失败时直接 return 500，跳过了 setCameraPower(false)，
    // 结果"关闭摄像头"之后 OV5640 仍在通电耗电发热。
''', "")
    once("    setCameraPower(false);\n    delay(80);\n", "")
    start = text.index("  // 传感器先进软件掉电，再反初始化")
    end = text.index("  cameraOn = false;", start)
    text = text[:start] + '''  cameraSoftwareStandby();
  esp_err_t err = esp_camera_deinit();
  cameraDeinitFailed = (err != ESP_OK);
  lastCameraDeinitErr = err;
  if (err != ESP_OK) logPrintf("[Camera] deinit returned %d", err);

''' + text[end:]
    once('  json += "\\\"pwdn_level\\\":" + String(digitalRead(CAM_PWDN)) + ",";\n',
         '  json += "\\\"pwdn_level\\\":null,\\\"motion_lease\\\":true,\\\"vibration_control\\\":true,";\n')
    once("  setCameraPower(false);\n\n  earlyLogPrint(\"[Camera] standby mode", "\n  earlyLogPrint(\"[Camera] standby mode")
    assert "CAM_PWDN" not in text and "setCameraPower(" not in text
    return text
