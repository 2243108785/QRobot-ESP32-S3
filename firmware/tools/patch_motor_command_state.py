"""Give the motor task sole ownership of drive and vibration outputs."""

from patch_stream_lifetime import replace_once


MOTOR_COMMAND_STATE = r'''// ====================== 异步电机指令处理 =========================
static constexpr uint32_t MOTOR_APP_LEASE_MS = 900;
static portMUX_TYPE motorCommandLock = portMUX_INITIALIZER_UNLOCKED;

struct MotorCommands {
  int movement = -1;
  int speed = 0;
  bool stopMovement = false;
  bool appLease = false;
  uint32_t appReceivedMs = 0;
  bool vibrationEnabled = false;
  bool vibrationChanged = false;
  bool stopVibration = false;
  int vibrationPower = 0;
};
static MotorCommands motorCommands;

static const char *motorDirectionName(int action) {
  switch (action) {
    case CMD_FORWARD:  return "FORWARD";
    case CMD_BACKWARD: return "BACKWARD";
    case CMD_LEFT:     return "LEFT";
    case CMD_RIGHT:    return "RIGHT";
    default:           return nullptr;
  }
}

static int getDefaultMotorSpeed() {
  portENTER_CRITICAL(&motorCommandLock);
  const int speed = DEFAULT_SPEED;
  portEXIT_CRITICAL(&motorCommandLock);
  return speed;
}

static int getDefaultVibrationPower() {
  portENTER_CRITICAL(&motorCommandLock);
  const int power = DEFAULT_POWER;
  portEXIT_CRITICAL(&motorCommandLock);
  return power;
}

static void setDefaultMotorSpeed(int speed) {
  portENTER_CRITICAL(&motorCommandLock);
  DEFAULT_SPEED = speed;
  portEXIT_CRITICAL(&motorCommandLock);
}

static void setDefaultVibrationPower(int power, bool applyToActive = false) {
  portENTER_CRITICAL(&motorCommandLock);
  DEFAULT_POWER = power;
  if (applyToActive && motorCommands.vibrationEnabled) {
    motorCommands.vibrationPower = power;
    motorCommands.vibrationChanged = true;
  }
  portEXIT_CRITICAL(&motorCommandLock);
}

// Returns whether a vibration on/off event is worth reporting to the UI.
static bool queueMotorCommand(int action, int speed, int power, bool appLease = false) {
  bool changed = false;
  portENTER_CRITICAL(&motorCommandLock);
  switch (action) {
    case CMD_FORWARD:
    case CMD_BACKWARD:
    case CMD_LEFT:
    case CMD_RIGHT: {
      const uint32_t receivedMs = millis();
      if (motorCommands.appLease && receivedMs - motorCommands.appReceivedMs >= MOTOR_APP_LEASE_MS) {
        motorCommands.stopMovement = true;
      }
      motorCommands.movement = action;
      motorCommands.speed = speed;
      motorCommands.appLease = appLease;
      motorCommands.appReceivedMs = receivedMs;
      break;
    }
    case CMD_STOP:
    case CMD_ALL_STOP:
      motorCommands.movement = -1;
      motorCommands.stopMovement = true;
      motorCommands.appLease = false;
      if (action == CMD_STOP) break;
      // Fall through for all-stop.
    case CMD_VIBRATION_STOP:
      changed = motorCommands.vibrationEnabled;
      motorCommands.vibrationEnabled = false;
      motorCommands.vibrationChanged = false;
      motorCommands.stopVibration = true;
      break;
    case CMD_VIBRATION:
      changed = !motorCommands.vibrationEnabled;
      DEFAULT_POWER = power;
      motorCommands.vibrationEnabled = true;
      motorCommands.vibrationPower = power;
      motorCommands.vibrationChanged = true;
      break;
  }
  portEXIT_CRITICAL(&motorCommandLock);
  return changed;
}

struct NetworkMotorCommand {
  int action = -1;
  int speed = 0;
  int power = 0;
  bool appLease = false;
};

static bool applyNetworkMotorSetting(const String &text) {
  const char *data = text.c_str();
  if (*data != 'S' && *data != 'V') return false;
  const char *argument = data + 1;
  char *end = nullptr;
  const long value = strtol(argument, &end, 10);
  if (end == argument || *end != '\0') return false;
  if (*data == 'S') {
    const int speed = constrain(value, 0, 255);
    setDefaultMotorSpeed(speed);
    logPrintf("[MOTOR SPEED] %d", speed);
  } else {
    setDefaultVibrationPower(constrain(value, -255, 255), true);
  }
  return true;
}

static bool decodeNetworkMotorCommand(const String &text, NetworkMotorCommand &command) {
  const char *data = text.c_str();
  command.appLease = *data == 'R';
  if (command.appLease) ++data;
  if (data[0] < '0' || data[0] > '9' || data[1] < '0' || data[1] > '9') return false;
  command.action = (data[0] - '0') * 10 + (data[1] - '0');
  const char *argument = data + 2;
  if (command.appLease) {
    if (!motorDirectionName(command.action) || *argument == '\0') return false;
    for (; *argument; ++argument) {
      if (*argument < '0' || *argument > '9') return false;
      command.speed = command.speed * 10 + (*argument - '0');
      if (command.speed > 255) return false;
    }
    return true;
  }
  if (motorDirectionName(command.action)) {
    command.speed = *argument ? constrain(atol(argument), 0, 255) : getDefaultMotorSpeed();
    return true;
  }
  if (command.action == CMD_VIBRATION) {
    command.power = *argument ? constrain(atol(argument), -255, 255) : getDefaultVibrationPower();
    return true;
  }
  return command.action == CMD_STOP || command.action == CMD_VIBRATION_STOP || command.action == CMD_ALL_STOP;
}

void processMotorCommand() {
  static int appliedDirection = CMD_STOP;
  static int appliedSpeed = 0;
  static int appliedVibration = 0;
  int movement = -1;
  int speed = 0;
  int vibration = 0;
  bool vibrationChanged = false;
  portENTER_CRITICAL(&motorCommandLock);
  const uint32_t now = millis();
  if (motorCommands.appLease && now - motorCommands.appReceivedMs >= MOTOR_APP_LEASE_MS) {
    motorCommands.movement = -1;
    motorCommands.stopMovement = true;
    motorCommands.appLease = false;
  }
  // Run a latched stop before consuming any newer motion or vibration request.
  if (motorCommands.stopMovement) {
    movement = CMD_STOP;
    motorCommands.stopMovement = false;
  } else {
    movement = motorCommands.movement;
    speed = motorCommands.speed;
    motorCommands.movement = -1;
  }
  if (motorCommands.stopVibration) {
    vibrationChanged = true;
    motorCommands.stopVibration = false;
  } else if (motorCommands.vibrationChanged) {
    vibrationChanged = true;
    vibration = motorCommands.vibrationPower;
    motorCommands.vibrationChanged = false;
  }
  portEXIT_CRITICAL(&motorCommandLock);

  if (movement >= 0 && (movement != appliedDirection || speed != appliedSpeed)) {
    switch (movement) {
      case CMD_FORWARD:  Motor_Car_Forward(speed); break;
      case CMD_BACKWARD: Motor_Car_Backward(speed); break;
      case CMD_LEFT:     Motor_Car_Left(speed); break;
      case CMD_RIGHT:    Motor_Car_Right(speed); break;
      case CMD_STOP:     Motor_Car_Stop(); break;
    }
    appliedDirection = movement;
    appliedSpeed = speed;
  }
  if (vibrationChanged && vibration != appliedVibration) {
    Motor3_Run(vibration);
    appliedVibration = vibration;
  }
}

'''


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once('volatile int pendingMotorCmd = -1;\n\nvolatile int pendingMotorSpeed = 0;\n\n', '')
    once('bool vibrationEnabled = false; // 振动开关状态\n\n', '')
    once('void Vibration_On(int power) { Motor3_Run(power); }\nvoid Vibration_Off() { Motor3_Run(0); }\n', '')

    start = text.index('// ====================== 异步电机指令处理 =========================')
    end = text.index('// ====================== 电池电压读取', start)
    once(text[start:end], MOTOR_COMMAND_STATE)

    # BLE keeps its ACK and settings protocol; only the physical command path changes.
    once('    int act = atoi(cmd.substr(0, 2).c_str());\n    int speed = DEFAULT_SPEED;\n    int power = DEFAULT_POWER;',
         '    int act = atoi(cmd.substr(0, 2).c_str());\n    int speed = getDefaultMotorSpeed();\n    int power = getDefaultVibrationPower();')
    for action in ('FORWARD', 'BACKWARD', 'LEFT', 'RIGHT'):
        once(f'        pendingMotorCmd = CMD_{action};\n        pendingMotorSpeed = speed;',
             f'        queueMotorCommand(CMD_{action}, speed, power);')
    once('        Motor_Car_Stop();\n        pCharacteristic->setValue("ACK:STOP");',
         '        queueMotorCommand(CMD_STOP, 0, 0);\n        pCharacteristic->setValue("ACK:STOP");')
    once('''        vibrationEnabled = true;
        DEFAULT_POWER = power;
        Vibration_On(power);
        logPrintf("[Vibration] On speed=%d", power);''',
         '''        if (queueMotorCommand(CMD_VIBRATION, 0, power)) logPrintf("[Vibration] On speed=%d", power);''')
    once('''        vibrationEnabled = false;
        Vibration_Off();
        logPrint("[Vibration] Off");''',
         '''        if (queueMotorCommand(CMD_VIBRATION_STOP, 0, 0)) logPrint("[Vibration] Off");''')
    once('''        vibrationEnabled = false;
        Motor_All_Stop();
        logPrint("[MOTOR] ALL STOP");''',
         '''        queueMotorCommand(CMD_ALL_STOP, 0, 0);
        logPrint("[MOTOR] ALL STOP");''')
    once('''        DEFAULT_SPEED = speed;
        preferences.begin("motor", false);
        preferences.putInt("speed", DEFAULT_SPEED);
        preferences.end();
        logPrintf("[BLE] New DEFAULT_SPEED saved: %d", DEFAULT_SPEED);''',
         '''        setDefaultMotorSpeed(speed);
        Preferences settings;
        if (settings.begin("motor", false)) settings.putInt("speed", speed);
        logPrintf("[BLE] New DEFAULT_SPEED saved: %d", speed);''')
    once('"DEFAULT_SPEED:%d", DEFAULT_SPEED);', '"DEFAULT_SPEED:%d", getDefaultMotorSpeed());')
    once('''        DEFAULT_POWER = constrain(atoi(cmd.substr(2).c_str()), -255, 255);
        preferences.begin("motor", false);
        preferences.putInt("power", DEFAULT_POWER);  // ✅ 保存到 NVS
        preferences.end();
        logPrintf("[BLE] New DEFAULT_POWER saved: %d", DEFAULT_POWER);''',
         '''        const int newPower = constrain(atoi(cmd.substr(2).c_str()), -255, 255);
        setDefaultVibrationPower(newPower);
        Preferences settings;
        if (settings.begin("motor", false)) settings.putInt("power", newPower);
        logPrintf("[BLE] New DEFAULT_POWER saved: %d", newPower);''')
    once('"DEFAULT_POWER:%d", DEFAULT_POWER);', '"DEFAULT_POWER:%d", getDefaultVibrationPower());')

    start = text.index('  String cmd = server.arg("cmd");', text.index('void handleControl() {'))
    end = text.index('  server.send(200, "text/plain", "CMD_EXECUTED:', start)
    once(text[start:end], '''  const String cmd = server.arg("cmd");
  if (!applyNetworkMotorSetting(cmd)) {
    NetworkMotorCommand command;
    if (!decodeNetworkMotorCommand(cmd, command)) {
      server.send(400, "text/plain", "INVALID_MOTOR_COMMAND");
      return;
    }
    queueMotorCommand(command.action, command.speed, command.power, command.appLease);
  }

''')
    once('"%d", DEFAULT_SPEED);', '"%d", getDefaultMotorSpeed());')
    once('''  DEFAULT_SPEED = newSpeed;

  preferences.begin("motor", false);
  preferences.putInt("speed", DEFAULT_SPEED);
  preferences.end();

  char buf[64];
  snprintf(buf, sizeof(buf), "Speed updated to %d", DEFAULT_SPEED);
  logPrint(buf);
  server.send(200, "text/plain", "Speed updated to " + String(DEFAULT_SPEED));''',
         '''  setDefaultMotorSpeed(newSpeed);
  Preferences settings;
  if (settings.begin("motor", false)) settings.putInt("speed", newSpeed);

  char buf[64];
  snprintf(buf, sizeof(buf), "Speed updated to %d", newSpeed);
  logPrint(buf);
  server.send(200, "text/plain", "Speed updated to " + String(newSpeed));''')
    once('"%d", DEFAULT_POWER);', '"%d", getDefaultVibrationPower());')
    once('''  DEFAULT_POWER = newPower;

  preferences.begin("motor", false);
  preferences.putInt("power", DEFAULT_POWER);
  preferences.end();

  char buf[64];
  snprintf(buf, sizeof(buf), "Power updated to %d", DEFAULT_POWER);''',
         '''  setDefaultVibrationPower(newPower);
  Preferences settings;
  if (settings.begin("motor", false)) settings.putInt("power", newPower);

  char buf[64];
  snprintf(buf, sizeof(buf), "Power updated to %d", newPower);''')

    start = text.index('  // hide raw websocket command', text.index('void webSocketEvent(uint8_t num,\n'))
    end = text.index('\n}', start)
    assert 'static int lastDirection = -1;' in text[start:end], 'motor direction log patch must run first'
    once(text[start:end], '''  if (applyNetworkMotorSetting(cmd)) return;

  NetworkMotorCommand command;
  if (!decodeNetworkMotorCommand(cmd, command)) {
    logPrintf("[WS] unknown command: %s", cmd.c_str());
    return;
  }
  const bool changed = queueMotorCommand(command.action, command.speed, command.power, command.appLease);
  static int lastDirection = -1;
  const char *direction = motorDirectionName(command.action);
  if (direction) {
    if (command.action != lastDirection) logPrintf("[MOTOR] %s speed=%d", direction, command.speed);
    lastDirection = command.action;
  } else if (command.action == CMD_STOP || command.action == CMD_ALL_STOP) {
    if (command.action != lastDirection) logPrint(command.action == CMD_STOP ? "[MOTOR] STOP" : "[MOTOR] ALL STOP");
    lastDirection = command.action;
  } else if (changed) {
    if (command.action == CMD_VIBRATION) logPrintf("[Vibration] On speed=%d", command.power);
    else logPrint("[Vibration] Off");
  }''')
    return text
