"""Build the QRobot v189 software-camera firmware and its device web page.

The historical, ordered patch definitions are frozen in templates/patch_catalog.json.
The final software-camera patches remain readable Python modules beside this script.
"""
import argparse
import json
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parent.parent
TEMPLATES = FIRMWARE / "templates"
A_CPP = TEMPLATES / "base_main.cpp.in"
A_HTML = TEMPLATES / "base_index.html"


# ============================================================
# 1. 与 606 硬件无关的补丁：跳过
# ============================================================
SKIP = {
    # 舵机 / PCA9685
    "舵机行程上限收敛到实测值", "舵机软限位", "舵机卸力状态变量", "下发脉宽即恢复限位",
    "停信号标记卸力", "卸力/限位接口", "状态里增加 released", "/pca 寄存器回读接口",
    "setup 注册 /pca 路由",
    # /camtest（B 的摄像头外部电源开关验证，606 用 PWDN 脚，没这套）
    "/camtest 电源开关验证", "setup 注册 /camtest 路由", "移除 /camtest 路由",
    # 删除摄像头电源常量 / 断电注释（606 必须保留 setCameraPower 与 CAM_PWDN）
    "移除摄像头电源控制常量 A", "移除摄像头电源控制常量 B", "清理待机路径里的断电注释",
    "pin_pwdn 注释更新", "文件头注释更新",
    # HTML：舵机 UI
    "舵机按钮替换脉宽显示", "移除脉宽元素引用", "状态处理改为读取 released",
    "失败分支移除脉宽元素", "舵机卸力按钮 JS", "舵机按钮样式",
}

# ============================================================
# 2. 需要改写的补丁（锚点或内容依赖 B 硬件层）
# ============================================================
R_ANCHOR_POWER = r"""int DEFAULT_POWER = 255; // 初始振动电机速度"""

R_NEW_POWER = R_ANCHOR_POWER + r"""

// ====================== 输出保护参数（电机软启动） ======================
// 参数可用 /protect 在线调整并存入 NVS：
//   /protect                                查看
//   /protect?motor=0                        关闭电机软启动（默认开）
//   /protect?ramp_step=20&ramp_ms=10        斜坡步长 / 步间隔（0→255 约 130ms）
// 注：错峰启动已按需求整体移除 —— 两个驱动电机永远同时启动，不会出现单边先转导致跑偏。
#define MOTOR_SOFTSTART_DEFAULT 1
#define MOTOR_RAMP_STEP_DEFAULT 20
#define MOTOR_RAMP_MS_DEFAULT 10

bool     motorSoftStartEnabled = (MOTOR_SOFTSTART_DEFAULT != 0);
int      motorRampStep = MOTOR_RAMP_STEP_DEFAULT;
uint32_t motorRampIntervalMs = MOTOR_RAMP_MS_DEFAULT;

void Protection_LoadConfig() {
  preferences.begin("protect", true);
  motorSoftStartEnabled = preferences.getBool("softstart", MOTOR_SOFTSTART_DEFAULT != 0);
  int step = preferences.getInt("step", MOTOR_RAMP_STEP_DEFAULT);
  int rampMs = preferences.getInt("rampms", MOTOR_RAMP_MS_DEFAULT);
  preferences.end();

  motorRampStep = constrain(step, 1, 255);
  motorRampIntervalMs = (uint32_t)constrain(rampMs, 1, 200);

  Serial.printf("[PROTECT] softstart=%d step=%d ramp_ms=%lu\n",
                motorSoftStartEnabled ? 1 : 0, motorRampStep,
                (unsigned long)motorRampIntervalMs);
}

void Protection_SaveConfig() {
  preferences.begin("protect", false);
  preferences.putBool("softstart", motorSoftStartEnabled);
  preferences.putInt("step", motorRampStep);
  preferences.putInt("rampms", (int)motorRampIntervalMs);
  preferences.end();
}
"""

# ---- 电机软启动：把 606 的三个直驱函数换成「目标值 + 斜坡」版 ----
R_ANCHOR_MOTOR = r"""void Motor1_Run(int speed) {
  digitalWrite(MOTOR1_DIR, speed > 0 ? HIGH : LOW);
  ledcWrite(MOTOR1_LEDC_CH, abs(speed));
}

void Motor2_Run(int speed) {
  digitalWrite(MOTOR2_DIR, speed > 0 ? HIGH : LOW);
  ledcWrite(MOTOR2_LEDC_CH, abs(speed));
}

void Motor3_Run(int power) {
  power = constrain(power, -255, 255);

  if (power == 0) {
    ledcWrite(MOTOR3_IN1_LEDC_CH, 0);  // IN1
    ledcWrite(MOTOR3_IN2_LEDC_CH, 0);  // IN2
  } else if (power > 0) {
    ledcWrite(MOTOR3_IN1_LEDC_CH, power);  // IN1 高，IN2 低（正转）
    ledcWrite(MOTOR3_IN2_LEDC_CH, 0);
  } else {
    ledcWrite(MOTOR3_IN1_LEDC_CH, 0);
    ledcWrite(MOTOR3_IN2_LEDC_CH, -power);  // IN1 低，IN2 高（反转）
  }
}"""

R_NEW_MOTOR = r"""// 电机索引：0=Motor1  1=Motor2  2=振动电机
int      motorTargetValue[3] = {0, 0, 0};
int      motorRampValue[3] = {0, 0, 0};
uint32_t motorRampLastMs[3] = {0, 0, 0};
uint32_t motorLastStartMs = 0;

// 直接把速度写到 GPIO / LEDC（内部函数，不再对外调用）
void MotorRaw_Apply(int idx, int speed) {
  speed = constrain(speed, -255, 255);

  if (idx == 0) {
    digitalWrite(MOTOR1_DIR, speed > 0 ? HIGH : LOW);
    ledcWrite(MOTOR1_LEDC_CH, abs(speed));
  } else if (idx == 1) {
    digitalWrite(MOTOR2_DIR, speed > 0 ? HIGH : LOW);
    ledcWrite(MOTOR2_LEDC_CH, abs(speed));
  } else {
    if (speed == 0) {
      ledcWrite(MOTOR3_IN1_LEDC_CH, 0);  // IN1
      ledcWrite(MOTOR3_IN2_LEDC_CH, 0);  // IN2
    } else if (speed > 0) {
      ledcWrite(MOTOR3_IN1_LEDC_CH, speed);  // IN1 高，IN2 低（正转）
      ledcWrite(MOTOR3_IN2_LEDC_CH, 0);
    } else {
      ledcWrite(MOTOR3_IN1_LEDC_CH, 0);
      ledcWrite(MOTOR3_IN2_LEDC_CH, -speed);  // IN1 低，IN2 高（反转）
    }
  }
}

// 设置目标速度：软启动时只走一小步，其余交给 Motor_UpdateRamp() 继续爬升。
// 停止（0）永远立即生效，保证安全。
void Motor_SetTarget(int idx, int speed) {
  speed = constrain(speed, -255, 255);
  motorTargetValue[idx] = speed;

  if (!motorSoftStartEnabled || speed == 0) {
    motorRampValue[idx] = speed;
    MotorRaw_Apply(idx, speed);
    return;
  }

  // 从 0 起步时打一条日志，便于观察软启动（不再有任何错峰/延后）
  if (motorRampValue[idx] == 0) {
    logPrintf("[MOTOR] softstart idx=%d target=%d", idx, speed);
  }

  int delta = speed - motorRampValue[idx];
  if (delta > motorRampStep) delta = motorRampStep;
  if (delta < -motorRampStep) delta = -motorRampStep;
  motorRampValue[idx] += delta;
  motorRampLastMs[idx] = millis();
  MotorRaw_Apply(idx, motorRampValue[idx]);
}

// 由 motorTask 每毫秒调用，把各电机现有速度缓慢推向目标值
void Motor_UpdateRamp() {
  if (!motorSoftStartEnabled) return;

  uint32_t now = millis();

  for (int i = 0; i < 3; i++) {
    int tgt = motorTargetValue[i];
    if (motorRampValue[i] == tgt) continue;
    if (now - motorRampLastMs[i] < motorRampIntervalMs) continue;

    int delta = tgt - motorRampValue[i];
    if (delta > motorRampStep) delta = motorRampStep;
    if (delta < -motorRampStep) delta = -motorRampStep;
    motorRampValue[i] += delta;
    motorRampLastMs[i] = now;
    MotorRaw_Apply(i, motorRampValue[i]);

    if (motorRampValue[i] == tgt) {
      logPrintf("[MOTOR] ramp done idx=%d value=%d", i, tgt);
    }
  }
}

void Motor1_Run(int speed) {
  Motor_SetTarget(0, speed);
}

void Motor2_Run(int speed) {
  Motor_SetTarget(1, speed);
}

void Motor3_Run(int power) {
  Motor_SetTarget(2, power);
}"""

# ---- /protect 接口：只保留电机软启动 ----
R_ANCHOR_PROTECT = r"""// ====================== setup ========================="""
R_NEW_PROTECT = r"""// ====================== 输出保护接口 ======================
// 用法：/protect 查看；/protect?motor=1&ramp_step=20&ramp_ms=10 调整
void handleProtect() {
  bool changed = false;

  if (server.hasArg("motor")) {
    motorSoftStartEnabled = (server.arg("motor").toInt() != 0);
    changed = true;
  }
  if (server.hasArg("ramp_step")) {
    motorRampStep = constrain(server.arg("ramp_step").toInt(), 1, 255);
    changed = true;
  }
  if (server.hasArg("ramp_ms")) {
    motorRampIntervalMs = (uint32_t)constrain(server.arg("ramp_ms").toInt(), 1, 200);
    changed = true;
  }

  if (changed) {
    Protection_SaveConfig();
    logPrintf("[PROTECT] softstart=%d step=%d ramp_ms=%lu",
              motorSoftStartEnabled ? 1 : 0, motorRampStep,
              (unsigned long)motorRampIntervalMs);
  }

  String json = "{";
  json += "\"softstart\":" + String(motorSoftStartEnabled ? "true" : "false") + ",";
  json += "\"ramp_step\":" + String(motorRampStep) + ",";
  json += "\"ramp_ms\":" + String((unsigned long)motorRampIntervalMs);
  json += "}";

  server.send(200, "application/json", json);
}

// ====================== setup ========================="""

# ---- /cam 诊断接口：去掉 B 的电源字段，换成 606 的 PWDN 电平 ----
R_ANCHOR_CAM = r"""// ====================== 输出保护接口 ======================"""
R_NEW_CAM = r"""// ====================== 摄像头状态诊断接口 ======================
// 用来客观确认"待机时摄像头到底有没有断电"：
//   /cam            查看 on / power_level / idle_ms / stream_clients 等
//   /cam?idle=20    设置空闲待机秒数（0 = 不自动待机），存 NVS
void handleCamDiag() {
  if (server.hasArg("idle")) {
    int sec = constrain(server.arg("idle").toInt(), 0, 3600);
    cameraIdleTimeoutMs = (uint32_t)sec * 1000UL;

    preferences.begin("cam", false);
    preferences.putInt("idle", sec);
    preferences.end();

    logPrintf("[Camera] idle timeout set to %d s", sec);
  }

  String json = "{";
  json += "\"on\":" + String(cameraOn ? "true" : "false") + ",";
  json += "\"starting\":" + String(cameraStarting ? "true" : "false") + ",";
  json += "\"initialized\":" + String(cameraInitialized ? "true" : "false") + ",";
  // 真实指标：驱动是否还挂着传感器（摄像头断电/反初始化后为 false）
  json += "\"sensor_ok\":" + String(esp_camera_sensor_get() != NULL ? "true" : "false") + ",";
  json += "\"pwdn_level\":" + String(digitalRead(CAM_PWDN)) + ",";
  json += "\"stations\":" + String(WiFi.softAPgetStationNum()) + ",";
  json += "\"stream_clients\":" + String(activeStreamClients) + ",";
  json += "\"idle_ms\":" + String((unsigned long)(millis() - lastCameraActivityMs)) + ",";
  json += "\"idle_timeout_ms\":" + String((unsigned long)cameraIdleTimeoutMs) + ",";
  json += "\"wake_requested\":" + String(cameraWakeRequested ? "true" : "false");
  json += "}";

  server.send(200, "application/json", json);
}

// ====================== 输出保护接口 ======================"""

# ---- 自检：PCA9685 / HX711 两项换成 WiFi AP / SPIFFS 网页 ----
R_OLD_SELFTEST_ITEMS = r"""  // 5. PCA9685（I2C 应答）
  {
    Wire.beginTransmission(PCA9685_ADDR);
    bool ok = (Wire.endTransmission() == 0);
    addItem("PCA9685 (0x40)", ok, ok ? "I2C 应答正常" : "无应答（检查 SDA/SCL/供电）");
  }

  // 6. HX711 应变片
  {
    int32_t raw = 0;
    bool ok = HX711_ReadRawOnce(raw, 250);
    addItem("HX711 应变片", ok, ok ? (String("原始值 ") + raw) : "读取超时（检查接线/供电）");
  }
"""

R_NEW_SELFTEST_ITEMS = r"""  // 5. WiFi 热点
  {
    IPAddress ip = WiFi.softAPIP();
    bool ok = ((WiFi.getMode() & WIFI_AP) != 0) && (uint32_t)ip != 0;
    addItem("WiFi 热点", ok, ok ? (String(WiFi.softAPSSID()) + " @ " + ip.toString())
                                : "热点未启动");
  }

  // 6. SPIFFS 网页
  {
    bool ok = SPIFFS.exists("/index.html");
    addItem("SPIFFS 网页", ok, ok ? "index.html 存在" : "index.html 缺失（请上传文件系统）");
  }
"""

# 自检补丁的「正文片段替换」：在原始 new 文本上做二次加工
TEXT_TRANSFORMS = {
    "自检与删除接口": [(R_OLD_SELFTEST_ITEMS, R_NEW_SELFTEST_ITEMS)],
}

REPLACE = {
    "输出保护参数": (R_ANCHOR_POWER, R_NEW_POWER),
    "电机软启动斜坡": (R_ANCHOR_MOTOR, R_NEW_MOTOR),
    "/protect 接口": (R_ANCHOR_PROTECT, R_NEW_PROTECT),
    "/cam 诊断接口": (R_ANCHOR_CAM, R_NEW_CAM),
    # 606 没有 /pca 路由，把 /cam 路由挂到 /protect 注册之后
    "setup 注册 /cam 路由": (
        '  server.on("/protect", HTTP_GET, handleProtect);',
        '  server.on("/protect", HTTP_GET, handleProtect);\n'
        '\n'
        '  // 摄像头状态诊断与待机时间调整（/cam）\n'
        '  server.on("/cam", HTTP_GET, handleCamDiag);',
    ),
}

# 只改锚点、正文沿用生成器版本的补丁：
#   tag -> (606 里真实存在的锚点, [(生成器正文里的旧片段, 新片段), ...])
REANCHOR = {
    # B 的 updateServoStatus() 在 606 里不存在，改挂到 updateFocusStatus() 之前
    "摄像头状态同步函数": (
        "    function updateFocusStatus() {",
        [("    function updateServoStatus() {", "    function updateFocusStatus() {")],
    ),
}

# 生成器往 CSS 末尾插「cover 裁切」+「拍照模式徽标」；
# 606 要求保持原视频填充方式（contain），所以只取后半段（拍照模式徽标），
# 并补一条「全局按钮微调」注释作为后续两条样式补丁的锚点。
CSS_GLOBAL_TWEAK = "/* ===== 全局按钮微调：高度与字号略微加大（置于最后以确保生效）===== */"

# 全部补丁打完之后，再做一次纯文本收尾替换
POST_REPLACE = [
    ('json += "\\"fw\\":\\"strain-606opt\\",";',
     'json += "\\"fw\\":\\"606-port\\",";'),
]

# 生成器里被舵机补丁顺手带上的改动，这里单独补：/control 的执行回包与未知命令日志
CUSTOM = [
    ("cpp_text",
     '    case CMD_VIBRATION:       Vibration_On(power); break;\n'
     '    case CMD_VIBRATION_STOP:  Vibration_Off(); break;\n'
     '    case CMD_ALL_STOP:        Motor_All_Stop(); break;\n'
     '    default: break;\n'
     '  }\n'
     '\n'
     '  // server.send(200, "text/plain", "CMD_EXECUTED: " + cmd);',
     '    case CMD_VIBRATION:       vibrationEnabled = true;  DEFAULT_POWER = power; Vibration_On(power); break;\n'
     '    case CMD_VIBRATION_STOP:  vibrationEnabled = false; Vibration_Off(); break;\n'
     '    case CMD_ALL_STOP:        vibrationEnabled = false; Motor_All_Stop(); break;\n'
     '    default:\n'
     '      logPrintf("[WEB] UNKNOWN CMD: act=%d, raw=%s", act, cmd.c_str());\n'
     '      break;\n'
     '  }\n'
     '\n'
     '  server.send(200, "text/plain", "CMD_EXECUTED: " + cmd);',
     "handleControl 回包与未知命令日志"),
]

# 上机实测（2026-11-30）暴露的两个问题，生成器里没有对应补丁，这里单独修：
#  1) 摄像头第三次自动唤醒时 esp_camera_init() 卡死不返回（传感器掉电后 SCCB 被拉住），
#     cameraStarting 永远为 true → /camera/power 一直 202、推流一直 "Camera is off"，只能重启。
#     → 初始化前 SCCB 探活 + 总线自恢复；上电稳定 150ms→300ms；加启动看门狗兜底。
#  2) 录像超过待机时长（20s）会被"摄像头空闲待机"中途掐断（stop_reason=camera idle）。
#     → 录像每帧记为摄像头活动。
HOTFIX = [
    ("cpp_text", '#include "esp_http_server.h"',
     '#include "esp_http_server.h"\n#include <Wire.h>\n#include <sys/socket.h>',
     "补 Wire.h / sys/socket.h（SCCB 探活 + 推流超时）"),

    ("cpp_text", 'volatile bool cameraWakeRequested = false;',
     'volatile bool cameraWakeRequested = false;\n'
     'uint32_t cameraStartMs = 0;   // 摄像头启动看门狗计时起点',
     "新增 cameraStartMs"),

    ("cpp_text", 'bool initCamera() {',
     '// 606 的摄像头 SCCB 走 GPIO40(SDA)/GPIO39(SCL)。传感器被断电时有概率把 SCL 拉低，\n'
     '// 下一次 esp_camera_init() 会卡在 I2C 事务里不返回（表现：一直 starting，推流 Camera is off）。\n'
     '// 这里在初始化前用 Wire 探活一次，失败则做 9 个时钟脉冲 + STOP 的总线自恢复。\n'
     'static bool cameraEverInited = false;   // 是否成功初始化过（用于区分首次上电）\n'
     '\n'
     'static void cameraBusRecover() {\n'
     '  pinMode(40, INPUT_PULLUP);\n'
     '  pinMode(39, OUTPUT);\n'
     '  digitalWrite(39, HIGH);\n'
     '  for (int i = 0; i < 9; i++) {\n'
     '    digitalWrite(39, LOW);  delayMicroseconds(6);\n'
     '    digitalWrite(39, HIGH); delayMicroseconds(6);\n'
     '  }\n'
     '  pinMode(40, OUTPUT);\n'
     '  digitalWrite(39, HIGH); delayMicroseconds(6);\n'
     '  digitalWrite(40, LOW);  delayMicroseconds(6);\n'
     '  digitalWrite(40, HIGH); delayMicroseconds(6);\n'
     '  pinMode(40, INPUT_PULLUP);\n'
     '}\n'
     '\n'
     'static bool cameraSccbProbe() {\n'
     '  Wire.begin(40, 39);\n'
     '  Wire.setClock(100000);\n'
     '  Wire.beginTransmission(0x3C);        // OV5640 SCCB 地址\n'
     '  uint8_t rc = Wire.endTransmission();\n'
     '  Wire.end();\n'
     '  return rc == 0;\n'
     '}\n'
     '\n'
     'bool initCamera() {',
     "initCamera 前置：SCCB 探活与总线自恢复"),

    ("cpp_text",
     '  if (cameraDeinitFailed) {\n'
     '    logPrint("[Camera] previous deinit failed, retry before init");\n'
     '    esp_camera_deinit();\n'
     '    cameraDeinitFailed = false;\n'
     '    delay(80);\n'
     '  }',
     '  if (cameraDeinitFailed) {\n'
     '    logPrint("[Camera] previous deinit failed, retry before init");\n'
     '    esp_camera_deinit();\n'
     '    cameraDeinitFailed = false;\n'
     '    delay(80);\n'
     '  }\n'
     '\n'
     '  // 重新上电时先确认传感器在 SCCB 上应答，避免驱动卡死在 I2C 事务里\n'
     '  if (cameraEverInited) {\n'
     '    if (!cameraSccbProbe()) {\n'
     '      logPrint("[Camera] SCCB probe failed -> recover bus");\n'
     '      cameraBusRecover();\n'
     '      delay(30);\n'
     '      if (!cameraSccbProbe()) {\n'
     '        logPrint("[Camera] SCCB still no ACK, abort init");\n'
     '        return false;\n'
     '      }\n'
     '    }\n'
     '    logPrint("[Camera] SCCB probe ok");\n'
     '  }',
     "initCamera 探活接线"),

    ("cpp_text", '  startCameraServer();  // 81端口服务器仅首次启动\n  return true;',
     '  startCameraServer();  // 81端口服务器仅首次启动\n'
     '  cameraEverInited = true;\n'
     '  return true;',
     "initCamera 成功后置位 cameraEverInited"),

    ("cpp_text", '  setCameraPower(true);\n  vTaskDelay(pdMS_TO_TICKS(150)); //150',
     '  setCameraPower(true);\n'
     '  vTaskDelay(pdMS_TO_TICKS(300)); // 掉电后重新上电：等传感器/AF 稳压稳定（150ms 偏短）',
     "上电稳定时间 150→300ms"),

    ("cpp_text",
     '      server.send(202, "text/plain", "starting");\n'
     '      return;\n'
     '    }\n'
     '\n'
     '    cameraStarting = true;',
     '      server.send(202, "text/plain", "starting");\n'
     '      return;\n'
     '    }\n'
     '\n'
     '    cameraStarting = true;\n'
     '    cameraStartMs = millis();',
     "handleCameraPower 记启动时刻"),

    ("cpp_text",
     '    logPrint("[Camera] WiFi client detected, auto start");\n'
     '\n'
     '    cameraStarting = true;',
     '    logPrint("[Camera] WiFi client detected, auto start");\n'
     '\n'
     '    cameraStarting = true;\n'
     '    cameraStartMs = millis();',
     "checkCameraAutoStart 记启动时刻"),

    ("cpp_text", '  cameraStarting = false;\n  cameraStartTaskHandle = NULL;',
     '  cameraStarting = false;\n'
     '  cameraStartMs = 0;\n'
     '  cameraStartTaskHandle = NULL;',
     "启动完成后清看门狗计时"),

    ("cpp_text", 'void loop() {\n\n  checkCameraAutoStart();',
     'void loop() {\n'
     '\n'
     '  // 摄像头启动看门狗：驱动在传感器掉电/总线异常时可能长时间不返回，\n'
     '  // 超时后强制复位状态，否则 /camera/power 永远 202、推流永远 "Camera is off"。\n'
     '  if (cameraStarting && cameraStartMs != 0 && (millis() - cameraStartMs) > 20000) {\n'
     '    logPrintf("[Camera] start timeout %lums -> force reset",\n'
     '              (unsigned long)(millis() - cameraStartMs));\n'
     '    cameraStarting = false;\n'
     '    cameraStartMs = 0;\n'
     '    cameraOn = false;\n'
     '    esp_camera_deinit();\n'
     '    setCameraPower(false);\n'
     '    cameraStartTaskHandle = NULL;   // 任务可能卡在驱动里，置空以便下次重建\n'
     '    cameraEnableRequest = false;    // 不再自动重试，等用户再次点开\n'
     '  }\n'
     '\n'
     '  checkCameraAutoStart();',
     "loop 加摄像头启动看门狗"),

    ("cpp_text", 'void Video_UpdateRecording() {\n  if (!videoRecording) return;',
     'void Video_UpdateRecording() {\n'
     '  if (!videoRecording) return;\n'
     '\n'
     '  // 录像本身就在用摄像头：每帧刷新活动时间，否则录像超过待机时长会被中途掐断\n'
     '  Camera_NoteActivity();',
     "录像期间记为摄像头活动"),

    ("cpp_text", '    // 基本摄像头已经可用，先开放视频流和状态查询。\n    cameraOn = true;',
     '    // 基本摄像头已经可用，先开放视频流和状态查询。\n'
     '    cameraOn = true;\n'
     '    cameraInitialized = true;   // 供 /cam 诊断如实反映"已初始化"',
     "初始化成功后置 cameraInitialized"),

    ("cpp_text", '    default:                return "unknown";',
     '    default: {\n'
     '      static char reasonBuf[24];\n'
     '      snprintf(reasonBuf, sizeof(reasonBuf), "other(%d)", (int)r);\n'
     '      return reasonBuf;\n'
     '    }',
     "重启原因未知值带上编号"),

    ("cpp_text", 'volatile int activeStreamSockfd = -1;',
     'volatile int activeStreamSockfd = -1;\n'
     '// 推流卡死定位/自恢复：记录 handler 当前停在哪个阶段，供 loop() 里的看门狗判断\n'
     'volatile uint8_t  streamStage = 0;      // 0=空闲 1=已进入 2=取到帧 3=互斥区完成 4=发送中 5=本帧完成\n'
     'volatile uint32_t streamStageMs = 0;',
     "推流阶段标记变量"),

    ("cpp_text", 'volatile uint32_t streamStageMs = 0;',
     'volatile uint32_t streamStageMs = 0;\n'
     'volatile uint32_t streamStallMs = 0;',
     "推流卡死计时变量"),

    ("cpp_text", '  activeStreamClients++;\n  Camera_NoteActivity();   // 有人拉流 = 正在使用摄像头',
     '  activeStreamClients++;\n'
     '  streamStage = 1;\n'
     '  streamStageMs = millis();\n'
     '  Camera_NoteActivity();   // 有人拉流 = 正在使用摄像头',
     "推流阶段1:已进入"),

    ("cpp_text", '    fb = esp_camera_fb_get();\n\n    if (!fb) {',
     '    fb = esp_camera_fb_get();\n'
     '    streamStage = 2;\n'
     '    streamStageMs = millis();\n'
     '\n    if (!fb) {',
     "推流阶段2:取到帧"),

    ("cpp_text", '    res = httpd_resp_send_chunk(req, "--frame\\r\\n", strlen("--frame\\r\\n"));',
     '    streamStage = 4;   // 进入发送阶段（阶段 3 由互斥区完成标记）\n'
     '    streamStageMs = millis();\n'
     '    res = httpd_resp_send_chunk(req, "--frame\\r\\n", strlen("--frame\\r\\n"));',
     "推流阶段4:开始发送"),

    ("cpp_text", '      xSemaphoreGive(cameraFrameMutex);\n    }',
     '      xSemaphoreGive(cameraFrameMutex);\n    }\n'
     '    streamStage = 3;\n'
     '    streamStageMs = millis();',
     "推流阶段3:互斥区完成"),

    ("cpp_text", '    if (fb) {\n      esp_camera_fb_return(fb);\n      fb = NULL;\n    }\n\n    if (res != ESP_OK) {',
     '    streamStage = 5;\n'
     '    streamStageMs = millis();\n'
     '\n'
     '    if (fb) {\n      esp_camera_fb_return(fb);\n      fb = NULL;\n    }\n\n    if (res != ESP_OK) {',
     "推流阶段5:本帧完成"),

    ("cpp_text", '  // 双保险：异常路径下如果仍持有 fb，确保归还。\n  if (fb) {',
     '  streamStage = 0;   // handler 即将退出\n'
     '\n'
     '  // 双保险：异常路径下如果仍持有 fb，确保归还。\n  if (fb) {',
     "推流退出清阶段"),

    ("cpp_text", '  streamStage = 1;\n  streamStageMs = millis();',
     '  streamStage = 1;\n  streamStageMs = millis();\n'
     '  logPrintf("[STREAM] enter fd=%d clients=%d", sockfd, (int)activeStreamClients);',
     "推流进入日志"),

    ("cpp_text", '  streamStage = 0;   // handler 即将退出',
     '  logPrintf("[STREAM] exit fd=%d", (int)activeStreamSockfd);\n'
     '  streamStage = 0;   // handler 即将退出',
     "推流退出日志"),

    ("cpp_text", 'volatile uint32_t streamStageMs = 0;',
     'volatile uint32_t streamStageMs = 0;\n'
     '// 推流心跳：handler 每发出一帧就 +1，loop() 靠它判断“还在推进”而不是“停在哪一步”\n'
     'volatile uint32_t streamFrameCounter = 0;',
     "推流心跳计数器"),

    ("cpp_text", '    streamStage = 5;\n    streamStageMs = millis();',
     '    streamStage = 5;\n    streamStageMs = millis();\n    streamFrameCounter++;',
     "推流心跳自增"),

    ("cpp_text", '  checkCameraAutoStart();\n\n  server.handleClient();',
     '  // 推流看门狗：IDF 4.4 的 httpd 没有发送超时。客户端锁屏 / 关页面 / 拔网时，\n'
     '  // httpd_resp_send_chunk() 会永久等待 TCP 发送队列腾空，81 口唯一的 httpd 任务\n'
     '  // 一卡死就再也不接受任何新连接（连 404 都发不出来）。\n'
     '  // 判断依据只能用“心跳是否推进”：handler 每发完一帧 streamFrameCounter+1，\n'
     '  // 3 秒没有推进就认定卡死 → shutdown 该 socket 逼 send 立刻返回错误。\n'
     '  {\n'
     '    static uint32_t streamSeenFrames = 0;\n'
     '    static bool streamProgressInit = false;\n'
     '    uint32_t curFrames = streamFrameCounter;\n'
     '\n'
     '    if (!streamProgressInit || curFrames != streamSeenFrames) {\n'
     '      streamSeenFrames = curFrames;\n'
     '      streamProgressInit = true;\n'
     '      streamStallMs = 0;\n'
     '    } else if (activeStreamClients > 0) {\n'
     '      if (streamStallMs == 0) {\n'
     '        streamStallMs = millis();\n'
     '      } else if (millis() - streamStallMs > 3000) {\n'
     '        static uint32_t streamStallLogMs = 0;\n'
     '        int fd = activeStreamSockfd;\n'
     '\n'
     '        streamStallMs = millis();   // 3 秒后再判断，避免刷屏\n'
     '        if (millis() - streamStallLogMs > 2000) {\n'
     '          streamStallLogMs = millis();\n'
     '          logPrintf("[STREAM] no frame for %lums (stage %u), force shutdown fd=%d",\n'
     '                    (unsigned long)(millis() - streamStallLogMs), (unsigned)streamStage, fd);\n'
     '        }\n'
     '        if (fd >= 0) {\n'
     '          shutdown(fd, SHUT_RDWR);\n'
     '          closeActiveStreamConnection();\n'
     '        }\n'
     '      }\n'
     '    } else {\n'
     '      streamStallMs = 0;\n'
     '    }\n'
     '  }\n'
     '\n'
     '  checkCameraAutoStart();\n\n  server.handleClient();',

     "loop 推流心跳看门狗"),

    ("cpp_text", 'volatile uint32_t streamStallMs = 0;',
     'volatile uint32_t streamStallMs = 0;\n'
     '// loop 侧观测值（仅调试用，/cam 输出）\n'
     'volatile uint32_t wdIters = 0;\n'
     'volatile uint32_t wdFrames = 0;\n'
     'volatile int      wdClients = -1;\n'
     'volatile uint32_t wdStallMs = 0;',
     "看门狗观测变量"),

    ("cpp_text", '    uint32_t curFrames = streamFrameCounter;',
     '    uint32_t curFrames = streamFrameCounter;\n'
     '    wdIters++;\n'
     '    wdFrames = curFrames;\n'
     '    wdClients = activeStreamClients;\n'
     '    wdStallMs = streamStallMs;',
     "看门狗观测赋值"),

    ("cpp_text", '  json += "\\"stream_clients\\":" + String(activeStreamClients) + ",";',
     '  json += "\\"stream_clients\\":" + String(activeStreamClients) + ",";\n'
     '  json += "\\"stream_stage\\":" + String((int)streamStage) + ",";\n'
     '  json += "\\"stream_frames\\":" + String(streamFrameCounter) + ",";\n'
     '  json += "\\"wd_iters\\":" + String(wdIters) + ",";\n'
     '  json += "\\"wd_frames\\":" + String(wdFrames) + ",";\n'
     '  json += "\\"wd_clients\\":" + String((int)wdClients) + ",";\n'
     '  json += "\\"wd_stall_ms\\":" + String(wdStallMs) + ",";',
     "/cam 输出看门狗观测"),

    ("cpp_text", '#include "esp_http_server.h"',
     '#include "esp_http_server.h"\n'
     '#include <errno.h>\n'
     '#include <sys/socket.h>',
     "recv 探测所需头文件"),

    ("cpp_text", '    if (fb) {\n      esp_camera_fb_return(fb);\n      fb = NULL;\n    }\n\n    if (res != ESP_OK) {\n      break;\n    }',
     '    if (fb) {\n      esp_camera_fb_return(fb);\n      fb = NULL;\n    }\n'
     '\n'
     '    // 客户端断开检测（关键）：IDF 4.4 的 httpd 对端关闭后 send 仍可能返回 ESP_OK，\n'
     '    // 于是 handler 会一直往死 socket 里写，永远不退出，独占 81 口唯一的 httpd 任务。\n'
     '    // 只有 recv 能看到 FIN/RST：非阻塞 peek 一个字节，0=对端关闭，<0 且非 EAGAIN=出错。\n'
     '    {\n'
     '      char probeByte;\n'
     '      int pr = recv(sockfd, &probeByte, 1, MSG_DONTWAIT | MSG_PEEK);\n'
     '\n'
     '      if (pr == 0 || (pr < 0 && errno != EAGAIN && errno != EWOULDBLOCK)) {\n'
     '        logPrintf("[STREAM] client closed fd=%d (recv=%d errno=%d), stop streaming",\n'
     '                  sockfd, pr, errno);\n'
     '        break;\n'
     '      }\n'
     '    }\n'
     '\n'
     '    if (res != ESP_OK) {\n      break;\n    }',
     "推流客户端断开探测"),

    ("cpp_text", '  logPrintf("[STREAM] enter fd=%d clients=%d", sockfd, (int)activeStreamClients);',
     '  logPrintf("[STREAM] enter fd=%d clients=%d", sockfd, (int)activeStreamClients);\n'
     '  int streamLogLeft = 5;   // 每个会话前 5 帧打印发送结果，用于定位“发成功但收不到”',
     "推流会话帧日志计数"),

    ("cpp_text", '    streamStage = 5;\n    streamStageMs = millis();\n    streamFrameCounter++;',
     '    streamStage = 5;\n    streamStageMs = millis();\n    streamFrameCounter++;\n'
     '\n'
     '    if (streamLogLeft > 0) {\n'
     '      streamLogLeft--;\n'
     '      logPrintf("[STREAM] fd=%d frame=%lu res=%d len=%u",\n'
     '                sockfd, (unsigned long)streamFrameCounter, (int)res, (unsigned)(fb ? fb->len : 0));\n'
     '    }',
     "推流帧发送结果日志"),

    ("cpp_text", 'void closeActiveStreamConnection() {\n  if (stream_httpd == NULL) {\n    return;\n  }',
     'void closeActiveStreamConnection() {\n'
     '  // 先用原始 shutdown 直接打断可能卡在 send 里的会话：\n'
     '  // httpd_sess_trigger_close() 只是给会话打关闭标记，叫不醒阻塞在 send 的 handler。\n'
     '  int curFd = activeStreamSockfd;\n'
     '  if (curFd >= 0) {\n'
     '    shutdown(curFd, SHUT_RDWR);\n'
     '  }\n'
     '\n'
     '  if (stream_httpd == NULL) {\n    return;\n  }',
     "关闭会话前先 shutdown"),

    ("cpp_text", '  int streamLogLeft = 5;   // 每个会话前 5 帧打印发送结果，用于定位“发成功但收不到”',
     '  int streamLogLeft = 5;   // 每个会话前 5 帧打印发送结果，用于定位“发成功但收不到”\n'
     '  uint32_t streamSessionStartMs = millis();',
     "推流会话起始时间"),

    ("cpp_text", '  logPrintf("[STREAM] enter fd=%d clients=%d", sockfd, (int)activeStreamClients);',
     '  {\n'
     '    struct sockaddr_in peerAddr;\n'
     '    socklen_t peerLen = sizeof(peerAddr);\n'
     '    char peerIp[16] = "?";\n'
     '    unsigned peerPort = 0;\n'
     '\n'
     '    if (getpeername(sockfd, (struct sockaddr *)&peerAddr, &peerLen) == 0) {\n'
     '      snprintf(peerIp, sizeof(peerIp), "%s", inet_ntoa(peerAddr.sin_addr));\n'
     '      peerPort = (unsigned)ntohs(peerAddr.sin_port);\n'
     '    }\n'
     '    logPrintf("[STREAM] enter fd=%d peer=%s:%u clients=%d",\n'
     '              sockfd, peerIp, peerPort, (int)activeStreamClients);\n'
     '  }',
     "推流会话对端地址日志"),

    ("cpp_text", '#include <errno.h>',
     '#include <errno.h>\n'
     '#include <arpa/inet.h>\n'
     '#include <netinet/in.h>',
     "对端地址所需头文件"),

    ("cpp_text", '  while (!streamStopRequested && cameraOn) {\n\n    uint32_t streamFrameStartMs = millis();',
     '  while (!streamStopRequested && cameraOn) {\n'
     '\n'
     '    // 会话硬上限：对端“TCP 还活着但根本没人读”时（笔记本休眠、网卡抽风、\n'
     '    // 进程被强杀留下的僵尸连接），send 永远不会报错，只能靠时间兜底。\n'
     '    if ((millis() - streamSessionStartMs) > STREAM_SESSION_MAX_MS) {\n'
     '      logPrintf("[STREAM] session cap %lus reached, close fd=%d",\n'
     '                (unsigned long)(STREAM_SESSION_MAX_MS / 1000), sockfd);\n'
     '      break;\n'
     '    }\n'
     '\n'
     '    uint32_t streamFrameStartMs = millis();',
     "推流会话硬上限"),

    ("cpp_text", '  if (stations == 0) {\n    cameraWakeRequested = false;   // 所有设备都断开 → 复位唤醒标志\n  }',
     '  if (stations == 0) {\n'
     '    cameraWakeRequested = false;   // 所有设备都断开 → 复位唤醒标志\n'
     '\n'
     '    // 设备全部离开 AP：此时 TCP 长连接往往既收不到 FIN 也发不出去，\n'
     '    // 只能由 AP 侧主动打断，否则 81 口会被一个僵尸会话焊死。\n'
     '    if (activeStreamClients > 0) {\n'
     '      logPrintf("[STREAM] all stations gone -> force close %d session(s)",\n'
     '                (int)activeStreamClients);\n'
     '      closeActiveStreamConnection();\n'
     '    }\n'
     '  }',
     "无客户端时强断推流"),

    ("cpp_text", 'volatile uint32_t streamStallMs = 0;\n// loop 侧观测值',
     '#define STREAM_SESSION_MAX_MS 600000UL   // 单个推流会话硬上限（10 分钟）\n'
     'volatile uint32_t streamStallMs = 0;\n// loop 侧观测值',
     "推流会话上限常量"),
]

def collect_ops():
    return json.loads((TEMPLATES / "patch_catalog.json").read_text(encoding="utf-8"))


def preseed_css(html, op):
    """把 4381 的后半段（拍照模式徽标）插到最后一个 </style> 之前

    生成器这条补丁的正文 = 「cover 裁切」+「拍照模式徽标」+「舵机卸力按钮样式」，
    606 只要中间那段，因此在舵机注释处截断。
    """
    old, new = op["old"], op["new"]
    tail = new[len(old):] if new.startswith(old) else new
    cut = tail.find('/* ===== 舵机"卸力 / 限位"切换按钮')
    if cut > 0:
        tail = tail[:cut]
    idx = html.rfind("</style>")
    assert idx > 0
    block = tail.strip("\n") + "\n\n" + CSS_GLOBAL_TWEAK + "\n\n"
    return html[:idx] + block + html[idx:]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write the generated firmware and web files")
    args = parser.parse_args()
    ops = collect_ops()

    texts = {
        "cpp_text": A_CPP.read_text(encoding="utf-8"),
        "html_text": A_HTML.read_text(encoding="utf-8"),
    }

    # 预置 CSS（拍照模式徽标 + 全局按钮微调注释），供后续样式补丁做锚点
    for op in ops:
        if op.get("preseed"):
            texts["html_text"] = preseed_css(texts["html_text"], op)
            print("预置 CSS：拍照模式徽标 + 全局按钮微调注释（未使用 cover 裁切）")

    ok, skipped, missed = [], [], []

    for op in ops:
        tag = op["tag"]
        if tag in SKIP:
            skipped.append((op["line"], tag))
            continue
        if op.get("preseed"):
            skipped.append((op["line"], tag))
            continue

        if tag in REPLACE:
            old, new = REPLACE[tag]
        elif tag in REANCHOR:
            old, subs = REANCHOR[tag]
            new = op["new"]
            for a, b in subs:
                assert a in new, "REANCHOR 正文里找不到片段: %s" % a
                new = new.replace(a, b)
        else:
            old, new = op["old"], op["new"]

        for a, b in TEXT_TRANSFORMS.get(tag, []):
            new = new.replace(a, b)
        text = texts[op["target"]]
        n = text.count(old)
        if n == 1:
            texts[op["target"]] = text.replace(old, new, 1)
            ok.append((op["line"], tag))
        else:
            missed.append((op["line"], tag, n, op["target"]))

    # 收尾补丁（生成器里没有对应调用，或需要脱离舵机语境单独落地的）
    for tgt, a, b, tag in CUSTOM + HOTFIX:
        text = texts[tgt]
        n = text.count(a)
        if n == 1:
            texts[tgt] = text.replace(a, b, 1)
            ok.append((0, tag))
        else:
            missed.append((0, tag, n, tgt))

    print("应用 %d 个补丁，跳过 %d 个，失败 %d 个" % (len(ok), len(skipped), len(missed)))

    if missed:
        print("\n===== 失败清单（锚点未命中 / 命中多次）=====")
        for line, tag, n, tgt in missed:
            print("  line %-5d %-6s %-2d 次  %s" % (line, tgt.replace("_text", ""), n, tag))

    if missed:
        raise SystemExit("补丁锚点检查失败")

    # 收尾替换（版本号里的固件标识等）
    for a, b in POST_REPLACE:
        for key in ("cpp_text", "html_text"):
            if a in texts[key]:
                texts[key] = texts[key].replace(a, b)
                print("收尾替换：%s" % a[:40])

    # 81 口推流：httpd 单任务 → WiFiServer + 每连接一个任务
    # （IDF 4.4 的 httpd 只有单任务，一个“TCP 活着但不读”的会话会把 81 口永久焊死）
    import patch_stream_server
    texts["cpp_text"] = patch_stream_server.apply(texts["cpp_text"])
    print("81 口推流：已改为 WiFiServer + 每连接一个任务")

    # 高清拍照安全：临时切换不改 NVS、PSRAM 不足跳过、UXGA 失败自动退回 HD
    import patch_hq_safety
    texts["cpp_text"] = patch_hq_safety.apply(texts["cpp_text"])
    print("高清拍照：临时切换 / PSRAM 保护 / HD 兜底 已就绪")

    # ZIP 导出：CRC 扫描整文件期间让出 CPU，避免 task_wdt（IDLE0 饿死）重启
    import patch_zip_wdt
    texts["cpp_text"] = patch_zip_wdt.apply(texts["cpp_text"])
    print("ZIP 导出：CRC 扫描让步已就绪")

    # 小问题清理：复位原因兜底 / NVS 噪声 / gdma 静音 / 电池系数可标定
    import patch_small_fixes
    texts["cpp_text"] = patch_small_fixes.apply(texts["cpp_text"])
    print("小问题清理：已应用")

    # SD 清空：连打包导出的 /export/media.zip 一起删，否则「已用空间」看起来没归零
    import patch_sd_clear
    texts["cpp_text"] = patch_sd_clear.apply(texts["cpp_text"])
    print("SD 清空：导出包一并清理 已就绪")

    # 切分辨率并发保护：流客户端没退干净就不 deinit，/frame 忙时回 503
    import patch_switch_guard
    texts["cpp_text"] = patch_switch_guard.apply(texts["cpp_text"])
    print("切分辨率保护：已应用")

    # 取消摄像头空闲自动待机（用户要求摄像头一直开着）
    import patch_no_idle_shutdown
    texts["cpp_text"] = patch_no_idle_shutdown.apply(texts["cpp_text"])
    print("摄像头自动关机：已取消")

    # 切分辨率一律整颗重建（只调 set_framesize 会抓不到帧 → 黑屏）
    import patch_rebuild_fix
    texts["cpp_text"] = patch_rebuild_fix.apply(texts["cpp_text"])
    print("切分辨率：一律整颗重建（修黑屏） 已就绪")

    # 重建后必须重新初始化 AF，否则 /camera/focus?cmd=status 的 ready 变 false，
    # 网页/APP 的「单次对焦 / 自动对焦」按钮会消失
    import patch_af_reinit
    texts["cpp_text"] = patch_af_reinit.apply(texts["cpp_text"])
    print("[AF] 重建后补一次 AF 初始化 已就绪")

    import patch_frame_diag
    texts["cpp_text"] = patch_frame_diag.apply(texts["cpp_text"])
    print("[frame] /cam 单帧请求及成功发送计数 已就绪")

    import patch_stream_lifetime
    texts["cpp_text"] = patch_stream_lifetime.apply(texts["cpp_text"])

    import patch_camera_transition
    texts["cpp_text"] = patch_camera_transition.apply(texts["cpp_text"])
    print("[camera] 串行化摄像头操作，启用异步切换 已就绪")

    import patch_log_threading
    texts["cpp_text"] = patch_log_threading.apply(texts["cpp_text"])

    import patch_af_bounded
    texts["cpp_text"] = patch_af_bounded.apply(texts["cpp_text"])

    import patch_motor_direction_logs
    texts["cpp_text"] = patch_motor_direction_logs.apply(texts["cpp_text"])

    import patch_vibration_in2_grounded
    texts["cpp_text"] = patch_vibration_in2_grounded.apply(texts["cpp_text"])
    import patch_motor_command_state
    import patch_bounded_io
    import patch_camera_software_standby
    import patch_606_maintenance
    import patch_app_restart
    import patch_system_watchdog
    import patch_motor_ordered_session
    import patch_zip_export_download
    import patch_checked_zip
    import patch_download_watchdog
    import patch_ap_drive_recovery
    import patch_web_stream_health
    texts["cpp_text"] = patch_motor_command_state.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_bounded_io.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_camera_software_standby.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_606_maintenance.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_app_restart.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_system_watchdog.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_motor_ordered_session.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_zip_export_download.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_checked_zip.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_download_watchdog.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_ap_drive_recovery.apply(texts["cpp_text"])
    texts["cpp_text"] = patch_web_stream_health.apply(texts["cpp_text"])

    web_html = patch_vibration_in2_grounded.apply_web(texts["html_text"], True)
    web_html = patch_web_stream_health.apply_web(web_html)
    if args.write:
        cpp = FIRMWARE / "src" / "main.cpp"
        page = FIRMWARE / "data" / "index.html"
        for output, content in ((cpp, texts["cpp_text"]), (page, web_html)):
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(content, encoding="utf-8", newline="\n")
            print(output)


if __name__ == "__main__":
    main()
