"""Drive vibration through GPIO2 when the driver IN2 is wired to ground."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once("const int MOTOR3_IN2 = 43;      // D6 / GPIO43，原 GPIO9\n",
         "// 振动驱动 IN2 接驱动板 GND，D6 / GPIO43 留给启动串口。\n")
    once("const int MOTOR3_IN2_LEDC_CH = 7;\n", "")
    once("// 电机 PWM 使用 4~7 通道，避开摄像头 LEDC_CHANNEL_0 / LEDC_TIMER_0。",
         "// 电机 PWM 使用 4~6 通道，避开摄像头 LEDC_CHANNEL_0 / LEDC_TIMER_0。")
    once("  // 电机 PWM 使用 LEDC 4~7，避免与摄像头 XCLK 的 LEDC channel 0 / timer 0 冲突。",
         "  // 电机 PWM 使用 LEDC 4~6，避开摄像头 XCLK 所用通道。")
    once('''    if (speed == 0) {
      ledcWrite(MOTOR3_IN1_LEDC_CH, 0);  // IN1
      ledcWrite(MOTOR3_IN2_LEDC_CH, 0);  // IN2
    } else if (speed > 0) {
      ledcWrite(MOTOR3_IN1_LEDC_CH, speed);  // IN1 高，IN2 低（正转）
      ledcWrite(MOTOR3_IN2_LEDC_CH, 0);
    } else {
      ledcWrite(MOTOR3_IN1_LEDC_CH, 0);
      ledcWrite(MOTOR3_IN2_LEDC_CH, -speed);  // IN1 低，IN2 高（反转）
    }''', '''    ledcWrite(MOTOR3_IN1_LEDC_CH, abs(speed));''')
    once("  Motor_SetTarget(2, power);", "  Motor_SetTarget(2, abs(constrain(power, -255, 255)));")
    once("void setup() {\n  Serial.begin(115200);", '''void setup() {
  // 先给输出锁存器置低，再切换引脚模式。
  digitalWrite(MOTOR3_IN1, LOW);
  pinMode(MOTOR3_IN1, OUTPUT);
  Serial.begin(115200);''')
    once('''  ledcSetup(MOTOR3_IN1_LEDC_CH, 1000, 8);
  ledcAttachPin(MOTOR3_IN1, MOTOR3_IN1_LEDC_CH);
  ledcSetup(MOTOR3_IN2_LEDC_CH, 1000, 8);
  ledcAttachPin(MOTOR3_IN2, MOTOR3_IN2_LEDC_CH);''', '''  ledcSetup(MOTOR3_IN1_LEDC_CH, 1000, 8);
  ledcWrite(MOTOR3_IN1_LEDC_CH, 0);
  ledcAttachPin(MOTOR3_IN1, MOTOR3_IN1_LEDC_CH);''')
    return text


def apply_web(text: str, unified_control: bool) -> str:
    text = replace_once(
        text,
        '<input type="range" min="-255" max="255" id="vibrationSlider" value="0" />',
        '<input type="range" min="0" max="255" id="vibrationSlider" value="0" />',
    )
    text = replace_once(text, '''            vibrationSlider.value = power;
            vibrationValue.innerText = power;''', '''            const strength = Math.min(255, Math.abs(power));
            vibrationSlider.value = strength;
            vibrationValue.innerText = strength;''')
    if not unified_control:
        return text

    text = replace_once(text, "    let vibrationActive = false;\n", "")
    text = replace_once(text, '''      if (cmd === "00" || cmd === "33") {
        currentDirection = "";
        vibrationActive = false;
      } else if (cmd.startsWith("13")) {
        vibrationActive = true;
      } else if (cmd.startsWith("31")) {
        vibrationActive = false;
      } else if (cmd === "11" || cmd === "12" || cmd === "21" || cmd === "22") {''', '''      if (cmd === "00" || cmd === "33") currentDirection = "";
      if (cmd === "13" || cmd === "31" || cmd === "33") {
        clearTimeout(vibrationThrottle);
        vibrationThrottle = null;
        if (cmd === "13") cmd += vibrationSlider.value;
      }
      if (cmd === "11" || cmd === "12" || cmd === "21" || cmd === "22") {''')
    return replace_once(text, '''        if (!sendMotorWS("V" + val)) {
          fetch("/power?value=" + val)
            .catch(e => log("振动强度设置失败: " + e));
        }

        if (vibrationActive) {
          sendMotorWS("13" + val);
        }''', '''        send("V" + val);''')
