"""Schedule an application-requested reboot after acknowledging the request."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once("static MotorCommands motorCommands;\n", '''static MotorCommands motorCommands;
// Set under motorCommandLock so no newer motor start can follow a reboot request.
static bool manualRestartPending = false;
static uint32_t manualRestartAtMs = 0;
''')
    once('''  bool changed = false;
  portENTER_CRITICAL(&motorCommandLock);
  switch (action) {''', '''  bool changed = false;
  portENTER_CRITICAL(&motorCommandLock);
  if (manualRestartPending && action != CMD_ALL_STOP && action != CMD_STOP &&
      action != CMD_VIBRATION_STOP) {
    portEXIT_CRITICAL(&motorCommandLock);
    return false;
  }
  switch (action) {''')
    once("// /version  固件构建时间与硬件信息，用于确认\"当前跑的是哪一版\"\n", '''static void handleAppRestart() {
  bool accepted = false;
  {
    MutexGuard camera(cameraOperationMutex);
    if (camera && !cameraStarting && !cameraRebuilding &&
        cameraSwitchState != CameraSwitchState::Pending && !photoInProgress &&
        !photoRequest && !videoRecording && !videoStartRequest &&
        !zipExportRequest && !zipExporting) {
      portENTER_CRITICAL(&motorCommandLock);
      manualRestartPending = true;
      portEXIT_CRITICAL(&motorCommandLock);
      queueMotorCommand(CMD_ALL_STOP, 0, 0);
      accepted = true;
    }
  }
  if (!accepted) {
    server.send(409, "text/plain", "CAMERA_OR_MEDIA_BUSY");
    return;
  }

  server.sendHeader("Cache-Control", "no-store");
  server.send(202, "application/json", "{\\\"boots\\\":" + String(bootCount) + "}");
  // Give the response and zero motor targets time to take effect before resetting.
  manualRestartAtMs = millis() + 400;
}

// /version  固件构建时间与硬件信息，用于确认"当前跑的是哪一版"
''')
    once('  server.on("/version", HTTP_GET, handleVersion);\n',
         '  server.on("/version", HTTP_GET, handleVersion);\n'
         '  server.on("/system/restart", HTTP_POST, handleAppRestart);\n')
    once("void loop() {\n\n  // 推流看门狗", '''void loop() {
  if (manualRestartPending) {
    if (static_cast<int32_t>(millis() - manualRestartAtMs) >= 0) ESP.restart();
    delay(2);
    return;
  }

  // 推流看门狗''')
    return text
