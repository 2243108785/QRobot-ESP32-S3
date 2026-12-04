"""Order APP motion across the independent HTTP and WebSocket connections."""

from patch_stream_lifetime import replace_once


ORDERED_STATE = r'''struct MotionOrder {
  uint64_t token = 0;
  uint32_t sequence = 0;
};

struct OrderedMotionSession {
  uint64_t token = 0;
  uint32_t sequence = 0;
  int lastAction = -1;
  int wsClient = -1;
  bool armed = false;
  bool ownsDrive = false;
};
static OrderedMotionSession orderedMotion;

// Caller holds motorCommandLock. A handoff cannot leave a queued command from the old owner.
static void revokeOrderedMotion() {
  if (orderedMotion.ownsDrive) {
    motorCommands.movement = -1;
    motorCommands.stopMovement = true;
    motorCommands.appLease = false;
  }
  orderedMotion = {};
}

static void forgetOrderedSocket(int client) {
  portENTER_CRITICAL(&motorCommandLock);
  if (orderedMotion.wsClient == client) revokeOrderedMotion();
  portEXIT_CRITICAL(&motorCommandLock);
}

static String motionTokenText(uint64_t token) {
  if (!token) return "";
  char value[17];
  snprintf(value, sizeof(value), "%08lx%08lx", (unsigned long)(token >> 32),
           (unsigned long)(token & UINT32_MAX));
  return value;
}

static String currentMotionSession() {
  portENTER_CRITICAL(&motorCommandLock);
  const uint64_t token = orderedMotion.token;
  portEXIT_CRITICAL(&motorCommandLock);
  return motionTokenText(token);
}

static void handleCreateMotionSession() {
  uint64_t token = (static_cast<uint64_t>(esp_random()) << 32) | esp_random();
  if (!token) token = 1;
  portENTER_CRITICAL(&motorCommandLock);
  const bool restarting = manualRestartPending;
  if (!restarting) {
    if (token == orderedMotion.token) token = token == UINT64_MAX ? 1 : token + 1;
    revokeOrderedMotion();
    orderedMotion.token = token;
  }
  portEXIT_CRITICAL(&motorCommandLock);
  server.sendHeader("Cache-Control", "no-store");
  if (restarting) {
    server.send(409, "text/plain", "DEVICE_RESTARTING");
    return;
  }
  server.send(201, "application/json", "{\"session\":\"" + motionTokenText(token) + "\"}");
}

static const char *decodeMotionOrder(const char *data, MotionOrder &order) {
  if (*data != 'Q') return data;
  ++data;
  for (int i = 0; i < 16; ++i, ++data) {
    const char digit = *data;
    if (digit >= '0' && digit <= '9') order.token = (order.token << 4) | (digit - '0');
    else if (digit >= 'a' && digit <= 'f') order.token = (order.token << 4) | (digit - 'a' + 10);
    else return nullptr;
  }
  if (!order.token || *data++ != '.') return nullptr;
  while (*data >= '0' && *data <= '9') {
    const uint32_t digit = *data++ - '0';
    if (order.sequence > (UINT32_MAX - digit) / 10) return nullptr;
    order.sequence = order.sequence * 10 + digit;
  }
  if (!order.sequence || *data++ != '.') return nullptr;
  return data;
}

'''


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once('static uint32_t manualRestartAtMs = 0;\n\n',
         'static uint32_t manualRestartAtMs = 0;\n\n' + ORDERED_STATE)
    once('''static bool queueMotorCommand(int action, int speed, int power, bool appLease = false) {
  bool changed = false;''', '''static bool queueMotorCommand(int action, int speed, int power, bool appLease = false,
                              MotionOrder order = {}, bool *accepted = nullptr, int wsClient = -1) {
  if (accepted) *accepted = false;
  bool changed = false;''')
    once('''  switch (action) {
    case CMD_FORWARD:
    case CMD_BACKWARD:
    case CMD_LEFT:
    case CMD_RIGHT: {''', '''  const bool direction = motorDirectionName(action) != nullptr;
  if (order.token) {
    const bool duplicateStop = order.sequence == orderedMotion.sequence &&
        action == orderedMotion.lastAction && (action == CMD_STOP || action == CMD_ALL_STOP);
    if (order.token != orderedMotion.token || order.sequence <= orderedMotion.sequence ||
        (direction && !orderedMotion.armed)) {
      const bool duplicate = order.token == orderedMotion.token && duplicateStop;
      if (duplicate && wsClient >= 0) orderedMotion.wsClient = wsClient;
      if (accepted) *accepted = duplicate;
      portEXIT_CRITICAL(&motorCommandLock);
      return false;
    }
    orderedMotion.sequence = order.sequence;
    orderedMotion.lastAction = action;
    if (wsClient >= 0) orderedMotion.wsClient = wsClient;
    if (action == CMD_STOP) orderedMotion.armed = true;
    if (action == CMD_ALL_STOP) orderedMotion.armed = false;
  } else if (action == CMD_STOP || action == CMD_ALL_STOP) {
    // A legacy stop remains authoritative and also revokes outstanding APP commands.
    orderedMotion = {};
  }
  if (direction) orderedMotion.ownsDrive = order.token != 0;
  if (action == CMD_STOP || action == CMD_ALL_STOP) orderedMotion.ownsDrive = false;
  if (accepted) *accepted = true;
  switch (action) {
    case CMD_FORWARD:
    case CMD_BACKWARD:
    case CMD_LEFT:
    case CMD_RIGHT: {''')
    once('''  int power = 0;
  bool appLease = false;
};''', '''  int power = 0;
  bool appLease = false;
  MotionOrder order;
};''')
    once('''static bool decodeNetworkMotorCommand(const String &text, NetworkMotorCommand &command) {
  const char *data = text.c_str();
  command.appLease''', '''static bool decodeNetworkMotorCommand(const String &text, NetworkMotorCommand &command) {
  const char *data = decodeMotionOrder(text.c_str(), command.order);
  if (!data) return false;
  command.appLease''')
    once('''  if (motorDirectionName(command.action)) {
    command.speed = *argument ? constrain(atol(argument), 0, 255) : getDefaultMotorSpeed();''', '''  if (command.order.token) {
    return !*argument && (command.action == CMD_STOP || command.action == CMD_ALL_STOP);
  }
  if (motorDirectionName(command.action)) {
    command.speed = *argument ? constrain(atol(argument), 0, 255) : getDefaultMotorSpeed();''')
    once('''    queueMotorCommand(command.action, command.speed, command.power, command.appLease);
  }

  server.send(200, "text/plain", "CMD_EXECUTED: " + cmd);''', '''    bool accepted = false;
    queueMotorCommand(command.action, command.speed, command.power, command.appLease,
                      command.order, &accepted);
    if (command.order.token && !accepted) {
      server.send(409, "text/plain", "MOTION_SESSION_EXPIRED");
      return;
    }
  }

  server.send(200, "text/plain", "CMD_EXECUTED: " + cmd);''')
    once('''  const bool changed = queueMotorCommand(command.action, command.speed, command.power, command.appLease);
  static int lastDirection''', '''  bool accepted = false;
  const bool changed = queueMotorCommand(command.action, command.speed, command.power, command.appLease,
                                          command.order, &accepted, num);
  if (command.order.token && !accepted) return;
  static int lastDirection''')
    once('''                    size_t length)
{
  if (type != WStype_TEXT) return;''', '''                    size_t length)
{
  if (type == WStype_DISCONNECTED) forgetOrderedSocket(num);
  if (type != WStype_TEXT) return;''')
    once('  server.on("/control", handleControl);',
         '  server.on("/control", handleControl);\n  server.on("/control/session", HTTP_POST, handleCreateMotionSession);')
    once(r'''  json += "\"stations\":" + String(WiFi.softAPgetStationNum()) + ",";''',
         r'''  json += "\"motion_ordered\":true,\"motion_session\":\"" + currentMotionSession() + "\",";
  json += "\"stations\":" + String(WiFi.softAPgetStationNum()) + ",";''')
    return text
