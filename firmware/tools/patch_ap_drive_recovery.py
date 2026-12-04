"""Stop and inhibit network-owned drive while the access point is rebuilt."""

from patch_stream_lifetime import replace_once


AP_DRIVE_STATE = r'''enum class DriveSource : uint8_t { None, Bluetooth, Network };

struct ApDriveRecovery {
  bool networkInhibited = false;
  bool legacyNeutralRequired = false;
  uint32_t requested = 0;
  uint32_t acknowledged = 0;
};
static ApDriveRecovery apDrive;

'''


AP_DRIVE_FUNCTIONS = r'''// Only motorTask writes the motor outputs. The AP worker can wait for a completed stop.
static bool pauseNetworkDriveForApRecovery() {
  portENTER_CRITICAL(&motorCommandLock);
  apDrive.networkInhibited = true;
  apDrive.legacyNeutralRequired = true;
  orderedMotion = {};
  if (motorCommands.movementSource == DriveSource::Network) {
    motorCommands.movement = -1;
    motorCommands.movementSource = DriveSource::None;
    motorCommands.appLease = false;
  }
  if (motorCommands.activeDriveSource == DriveSource::Network) motorCommands.appLease = false;
  if (++apDrive.requested == 0) ++apDrive.requested;
  const uint32_t request = apDrive.requested;
  portEXIT_CRITICAL(&motorCommandLock);

  const uint32_t start = millis();
  do {
    portENTER_CRITICAL(&motorCommandLock);
    const bool acknowledged = apDrive.acknowledged == request;
    portEXIT_CRITICAL(&motorCommandLock);
    if (acknowledged) return true;
    vTaskDelay(pdMS_TO_TICKS(1));
  } while (millis() - start < 100);
  return false;
}

static void resumeNetworkDriveAfterApRecovery() {
  portENTER_CRITICAL(&motorCommandLock);
  apDrive.networkInhibited = false;
  portEXIT_CRITICAL(&motorCommandLock);
}

static void appendApDriveStatus(String &json) {
  portENTER_CRITICAL(&motorCommandLock);
  const ApDriveRecovery recovery = apDrive;
  const DriveSource source = motorCommands.activeDriveSource;
  portEXIT_CRITICAL(&motorCommandLock);
  const char *owner = source == DriveSource::Network ? "network" :
                      source == DriveSource::Bluetooth ? "ble" : "none";
  json += "\"network_drive_inhibited\":" + String(recovery.networkInhibited ? "true" : "false") + ",";
  json += "\"legacy_drive_neutral_required\":" + String(recovery.legacyNeutralRequired ? "true" : "false") + ",";
  json += "\"ap_drive_stop_pending\":" + String(recovery.requested != recovery.acknowledged ? "true" : "false") + ",";
  json += "\"drive_owner\":\"" + String(owner) + "\",";
}

'''


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once('struct MotorCommands {\n  int movement = -1;', AP_DRIVE_STATE + '''struct MotorCommands {
  DriveSource movementSource = DriveSource::None;
  DriveSource activeDriveSource = DriveSource::None;
  int movement = -1;''')
    once('static OrderedMotionSession orderedMotion;\n\n',
         'static OrderedMotionSession orderedMotion;\n\n' + AP_DRIVE_FUNCTIONS)
    once('''  const bool restarting = manualRestartPending;
  if (!restarting) {''', '''  const bool restarting = manualRestartPending;
  const bool recovering = apDrive.networkInhibited;
  if (!restarting && !recovering) {''')
    once('''    server.send(409, "text/plain", "DEVICE_RESTARTING");
    return;
  }
  server.send(201''', '''    server.send(409, "text/plain", "DEVICE_RESTARTING");
    return;
  }
  if (recovering) {
    server.send(503, "text/plain", "NETWORK_DRIVE_INHIBITED");
    return;
  }
  server.send(201''')
    once('''                              MotionOrder order = {}, bool *accepted = nullptr, int wsClient = -1) {''',
         '''                              MotionOrder order = {}, bool *accepted = nullptr, int wsClient = -1,
                              DriveSource source = DriveSource::None) {''')
    once('''  const bool direction = motorDirectionName(action) != nullptr;
  if (order.token) {''', '''  const bool direction = motorDirectionName(action) != nullptr;
  if (source == DriveSource::Network && direction &&
      (apDrive.networkInhibited || (!order.token && apDrive.legacyNeutralRequired))) {
    portEXIT_CRITICAL(&motorCommandLock);
    return false;
  }
  if (order.token) {''')
    once('''    // A legacy stop remains authoritative and also revokes outstanding APP commands.
    orderedMotion = {};
  }''', '''    // A legacy stop remains authoritative and also revokes outstanding APP commands.
    orderedMotion = {};
    if (source == DriveSource::Network && !apDrive.networkInhibited) apDrive.legacyNeutralRequired = false;
  }''')
    once('''      motorCommands.movement = action;
      motorCommands.speed = speed;''', '''      motorCommands.movement = action;
      motorCommands.movementSource = source;
      motorCommands.speed = speed;''')

    # Advertise and acknowledge the stop only from the motor task, after both wheel outputs are applied.
    once('''  bool vibrationChanged = false;
  portENTER_CRITICAL(&motorCommandLock);
  const uint32_t now = millis();''', '''  bool vibrationChanged = false;
  portENTER_CRITICAL(&motorCommandLock);
  const uint32_t recovery = apDrive.requested != apDrive.acknowledged ? apDrive.requested : 0;
  if (recovery && motorCommands.activeDriveSource == DriveSource::Network) motorCommands.stopMovement = true;
  const uint32_t now = millis();''')
    once('''  if (motorCommands.stopMovement) {
    movement = CMD_STOP;
    motorCommands.stopMovement = false;
  } else {
    movement = motorCommands.movement;
    speed = motorCommands.speed;
    motorCommands.movement = -1;
  }''', '''  if (motorCommands.stopMovement) {
    movement = CMD_STOP;
    motorCommands.activeDriveSource = DriveSource::None;
    motorCommands.stopMovement = false;
  } else if (!recovery) {
    movement = motorCommands.movement;
    speed = motorCommands.speed;
    if (movement >= 0) {
      // Mark the selected source before releasing the lock so a racing recovery also stops it.
      motorCommands.activeDriveSource = speed ? motorCommands.movementSource : DriveSource::None;
    }
    motorCommands.movement = -1;
    motorCommands.movementSource = DriveSource::None;
  }''')
    once('''  if (vibrationChanged && vibration != appliedVibration) {
    Motor3_Run(vibration);''', '''  if (recovery) {
    portENTER_CRITICAL(&motorCommandLock);
    apDrive.acknowledged = recovery;
    portEXIT_CRITICAL(&motorCommandLock);
  }
  if (vibrationChanged && vibration != appliedVibration) {
    Motor3_Run(vibration);''')

    for direction in ('FORWARD', 'BACKWARD', 'LEFT', 'RIGHT'):
        once(f'        queueMotorCommand(CMD_{direction}, speed, power);',
             f'        queueMotorCommand(CMD_{direction}, speed, power, false, {{}}, nullptr, -1, DriveSource::Bluetooth);')
    once('''                      command.order, &accepted);
    if (command.order.token && !accepted) {
      server.send(409, "text/plain", "MOTION_SESSION_EXPIRED");
      return;
    }''', '''                      command.order, &accepted, -1, DriveSource::Network);
    if (!accepted && (command.order.token || motorDirectionName(command.action))) {
      server.send(409, "text/plain", command.order.token ? "MOTION_SESSION_EXPIRED" : "NETWORK_DRIVE_BLOCKED");
      return;
    }''')
    once('''                                          command.order, &accepted, num);
  if (command.order.token && !accepted) return;''', '''                                          command.order, &accepted, num, DriveSource::Network);
  if (!accepted) return;''')

    once('''static bool restartAccessPoint(bool &stopped) {
  streamCleanupRequested = true;''', '''static bool restartAccessPoint(bool &stopped) {
  if (!pauseNetworkDriveForApRecovery()) {
    // The existing motor TWDT and AP recovery deadline can still reset the chip.
    // Do not drop the radio or enable network drive while wheel state is unconfirmed.
    stopped = false;
    logPrint("[WIFI] AP recovery skipped: motor stop not acknowledged");
    return false;
  }
  // LEDC applies the zero duty at its next 1 kHz PWM cycle.
  vTaskDelay(pdMS_TO_TICKS(2));
  streamCleanupRequested = true;''')
    once('''    WiFi.setTxPower(static_cast<wifi_power_t>(wifiTxPowerDbm * 4));
  }
  return started;''', '''    WiFi.setTxPower(static_cast<wifi_power_t>(wifiTxPowerDbm * 4));
    resumeNetworkDriveAfterApRecovery();
  }
  return started;''')
    anchor = r'''  json += "\"motion_ordered\":true,\"motion_session\":\"" + currentMotionSession() + "\",";'''
    once(anchor, anchor + '\n  appendApDriveStatus(json);')
    return text
