# -*- coding: utf-8 -*-
"""摄像头和推流任务只入队，由 WebSocket 任务统一发送日志。"""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once("bool logReadyForWeb = false;", """bool logReadyForWeb = false;
static SemaphoreHandle_t logMutex = nullptr;
static QueueHandle_t webLogQueue = nullptr;
struct WebLogLine { char text[256]; };""")
    start = text.index("void logPrint(const String& rawMsg) {")
    end = text.index("void logPrintf(", start)
    text = text[:start] + r'''void logPrint(const String& msg) {
  {
    MutexGuard lock(logMutex, pdMS_TO_TICKS(20));
    if (lock) {
      logBuffer += msg + "\n";
      if (logBuffer.length() > 4096) logBuffer.remove(0, logBuffer.length() - 4096);
    }
  }
  Serial.println(msg);
  if (webLogQueue) {
    WebLogLine line;
    msg.toCharArray(line.text, sizeof(line.text));
    xQueueSend(webLogQueue, &line, 0);
  }
}

''' + text[end:]
    once("  String filtered = logBuffer;", """  String filtered;
  {
    MutexGuard lock(logMutex, pdMS_TO_TICKS(20));
    if (lock) filtered = logBuffer;
  }""")
    once('  logBuffer = "";', '''  {
    MutexGuard lock(logMutex, pdMS_TO_TICKS(20));
    if (lock) logBuffer = "";
  }''')
    once("    logBuffer += earlyLog;", """    MutexGuard lock(logMutex, pdMS_TO_TICKS(20));
    if (lock) logBuffer += earlyLog;""")
    once("    webSocket.loop();\n    vTaskDelay", """    webSocket.loop();
    WebLogLine line;
    for (int i = 0; i < 4 && webLogQueue && xQueueReceive(webLogQueue, &line, 0); ++i) {
      webSocket.broadcastTXT(line.text);
    }
    vTaskDelay""")
    once("  Serial.begin(115200);", """  Serial.begin(115200);
  logMutex = xSemaphoreCreateMutex();
  webLogQueue = xQueueCreate(16, sizeof(WebLogLine));""")
    return text
