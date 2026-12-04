"""Broadcast drive direction changes without echoing every joystick speed."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    start = text.index("void webSocketEvent(uint8_t num,\n")
    end = text.index("// ====================== WebSocket 独立任务", start)
    handler = text[start:end]
    old = handler[handler.index("  switch (act) {"):handler.index("    case CMD_VIBRATION:      Vibration_On")]
    handler = replace_once(handler, old, '''  static int lastDirection = -1;
  const char *direction = nullptr;
  switch (act) {
    case CMD_FORWARD:  direction = "FORWARD"; break;
    case CMD_BACKWARD: direction = "BACKWARD"; break;
    case CMD_LEFT:     direction = "LEFT"; break;
    case CMD_RIGHT:    direction = "RIGHT"; break;
  }
  if (direction) {
    pendingMotorSpeed = speed;
    pendingMotorCmd = act;
    if (act != lastDirection) logPrintf("[MOTOR] %s speed=%d", direction, speed);
    lastDirection = act;
    return;
  }

  switch (act) {
    case CMD_STOP:
      pendingMotorCmd = CMD_STOP;
      if (lastDirection != CMD_STOP) logPrint("[MOTOR] STOP");
      lastDirection = CMD_STOP;
      break;
''')
    handler = replace_once(
        handler,
        '    case CMD_ALL_STOP:       Motor_All_Stop(); logPrint("[MOTOR] ALL STOP"); break;',
        '''    case CMD_ALL_STOP:
      Motor_All_Stop();
      if (lastDirection != CMD_ALL_STOP) logPrint("[MOTOR] ALL STOP");
      lastDirection = CMD_ALL_STOP;
      break;''',
    )
    return text[:start] + handler + text[end:]
