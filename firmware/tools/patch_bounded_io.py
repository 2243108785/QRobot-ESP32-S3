"""Keep log broadcasts and media downloads from stalling control requests."""

from patch_stream_lifetime import replace_once


def apply(text):
    def once(old, new):
        nonlocal text
        text = replace_once(text, old, new)

    once(
        "WebSocketsServer webSocket = WebSocketsServer(83);",
        r'''static bool socketWriteCanRetry(int error) {
  return error == EAGAIN || error == EWOULDBLOCK || error == EINTR ||
         error == ENOMEM || error == ENOBUFS;
}

class ControlWebSocketServer final : public WebSocketsServer {
 public:
  using WebSocketsServer::WebSocketsServer;

  bool canQueueLog() const {
    bool hasClient = false;
    for (uint8_t i = 0; i < WEBSOCKETS_SERVER_CLIENT_MAX; ++i) {
      if (_clients[i].status != WSC_CONNECTED || !_clients[i].tcp) continue;
      hasClient = true;
      if (!logs_[i].length) return true;
    }
    return !hasClient;
  }

  void queueLog(const char *line, size_t length) {
    if (!length || length >= sizeof(PendingLog::frame) - WEBSOCKETS_MAX_HEADER_SIZE) return;
    const uint32_t now = millis();
    for (uint8_t i = 0; i < WEBSOCKETS_SERVER_CLIENT_MAX; ++i) {
      PendingLog &pending = logs_[i];
      if (pending.length || _clients[i].status != WSC_CONNECTED || !_clients[i].tcp) continue;
      memcpy(pending.frame + WEBSOCKETS_MAX_HEADER_SIZE, line, length);
      pending.frame[WEBSOCKETS_MAX_HEADER_SIZE + length] = '\0';
      pending.length = length;
      pending.queuedAt = now;
    }
  }

  void sendPendingLogs() {
    const uint32_t now = millis();
    writingLog_ = true;
    for (uint8_t i = 0; i < WEBSOCKETS_SERVER_CLIENT_MAX; ++i) {
      PendingLog &pending = logs_[i];
      if (!pending.length) continue;
      // 单独丢弃超时客户端的日志，其余客户端不等待它的发送缓冲。
      if (now - pending.queuedAt >= 180) {
        pending.length = 0;
        continue;
      }
      // 为帧头保留空间，让库一次提交完整文本帧。
      if (sendTXT(i, pending.frame, pending.length, true)) pending.length = 0;
    }
    writingLog_ = false;
  }

 protected:
  size_t write(WSclient_t *client, uint8_t *data, size_t length) override {
    if (!writingLog_) return WebSockets::write(client, data, length);
    if (!client || !client->tcp) return 0;
    const int written = ::send(client->tcp->fd(), data, length, MSG_DONTWAIT);
    if (written == static_cast<int>(length)) return length;
    if (written < 0 && socketWriteCanRetry(errno)) return 0;
    // 断开已经发出部分帧的连接，避免后续文本或心跳接进不完整帧。
    logs_[client->num].length = 0;
    client->tcp->stop();
    return written > 0 ? static_cast<size_t>(written) : 0;
  }

  void runCbEvent(uint8_t num, WStype_t type, uint8_t *payload, size_t length) override {
    if (type == WStype_CONNECTED || type == WStype_DISCONNECTED) logs_[num].length = 0;
    WebSocketsServer::runCbEvent(num, type, payload, length);
  }

 private:
  struct PendingLog {
    uint8_t frame[WEBSOCKETS_MAX_HEADER_SIZE + 256];
    size_t length = 0;
    uint32_t queuedAt = 0;
  };
  PendingLog logs_[WEBSOCKETS_SERVER_CLIENT_MAX];
  bool writingLog_ = false;
};

ControlWebSocketServer webSocket(83);''',
    )
    once(
        """    WebLogLine line;
    for (int i = 0; i < 4 && webLogQueue && xQueueReceive(webLogQueue, &line, 0); ++i) {
      webSocket.broadcastTXT(line.text);
    }""",
        """    WebLogLine line;
    if (webSocket.canQueueLog() && webLogQueue && xQueueReceive(webLogQueue, &line, 0)) {
      webSocket.queueLog(line.text, strnlen(line.text, sizeof(line.text)));
    }
    webSocket.sendPendingLogs();""",
    )

    once(
        "SemaphoreHandle_t sdMutex = NULL;",
        "SemaphoreHandle_t sdMutex = NULL;\n"
        "static SemaphoreHandle_t downloadFileMutex = nullptr;",
    )
    for handler in ("handleSDDelete", "handleSDClear"):
        once(
            f"void {handler}() {{",
            f"""void {handler}() {{
  MutexGuard download(downloadFileMutex);
  if (downloadFileMutex && !download) {{
    server.send(409, "text/plain", "DOWNLOAD_BUSY");
    return;
  }}""",
        )
    once(
        """bool buildMediaZip(const String &zipPath, uint32_t &entryCountOut) {
  if (sdMutex) xSemaphoreTake(sdMutex, portMAX_DELAY);""",
        """bool buildMediaZip(const String &zipPath, uint32_t &entryCountOut) {
  MutexGuard download(downloadFileMutex, portMAX_DELAY);
  MutexGuard sd(sdMutex, portMAX_DELAY);""",
    )
    once(
        """  entryCountOut = entries.size();

  if (sdMutex) xSemaphoreGive(sdMutex);

  return true;""",
        """  entryCountOut = entries.size();
  return true;""",
    )

    once(
        "void handleDownloadSDFile() {",
        r'''static bool sendDownloadBytes(int fd, const uint8_t *data, size_t length) {
  constexpr uint32_t maxIdleMs = 2500;
  uint32_t lastProgress = millis();
  while (length) {
    if (millis() - lastProgress >= maxIdleMs) return false;
    const int written = send(fd, data, length, MSG_DONTWAIT);
    if (written > 0) {
      lastProgress = millis();
      data += written;
      length -= written;
    } else {
      if (written == 0 || !socketWriteCanRetry(errno)) return false;
      vTaskDelay(pdMS_TO_TICKS(2));
    }
  }
  return true;
}

class DownloadFileGuard {
 public:
  File file;
  ~DownloadFileGuard() {
    if (!file) return;
    MutexGuard lock(sdMutex, portMAX_DELAY);
    file.close();
  }
};

void handleDownloadSDFile() {''',
    )
    once(
        """  File file = SD.open(path, FILE_READ);

  if (!file || file.isDirectory()) {
    downloadServer.send(404, "text/plain", "FILE_NOT_FOUND");
    return;
  }

  String filename""",
        """  // FATFS 的文件锁关闭时也要阻止下载过程中的删除和重新生成。
  MutexGuard download(downloadFileMutex);
  if (!download) {
    downloadServer.send(409, "text/plain", "SD_BUSY");
    return;
  }
  DownloadFileGuard openedFile;
  File &file = openedFile.file;
  uint32_t fileSize = 0;
  bool isFile = false;
  bool sdBusy = false;
  {
    MutexGuard lock(sdMutex, pdMS_TO_TICKS(500));
    if (lock) {
      file = SD.open(path, FILE_READ);
      isFile = file && !file.isDirectory();
      if (isFile) fileSize = file.size();
    } else {
      sdBusy = true;
    }
  }
  if (sdBusy) {
    downloadServer.send(503, "text/plain", "SD_BUSY");
    return;
  }
  if (!isFile) {
    downloadServer.send(404, "text/plain", "FILE_NOT_FOUND");
    return;
  }

  String filename""",
    )
    once(
        """  WiFiClient client = downloadServer.client();
  uint32_t fileSize = file.size();""",
        """  WiFiClient client = downloadServer.client();
  const int fd = client.fd();""",
    )
    once(
        """    client.print(h);
    client.flush();
    file.close();
    delay(10);
    client.stop();
    return;""",
        """    sendDownloadBytes(fd, reinterpret_cast<const uint8_t *>(h.c_str()), h.length());
    client.stop();
    return;""",
    )
    once(
        """  uint32_t contentLen = (fileSize == 0) ? 0 : (end - start + 1);""",
        """  uint32_t contentLen = (fileSize == 0) ? 0 : (end - start + 1);
  if (reqMethod == HTTP_GET && contentLen) {
    bool seeked = false;
    {
      MutexGuard lock(sdMutex, pdMS_TO_TICKS(500));
      if (lock) seeked = file.seek(start);
    }
    if (!seeked) {
      downloadServer.send(503, "text/plain", "SD_BUSY");
      return;
    }
  }""",
    )
    start = text.index("  client.print(header);", text.index("void handleDownloadSDFile() {"))
    end = text.index("\nvoid initDownloadServer()", start)
    text = text[:start] + """  if (sendDownloadBytes(fd, reinterpret_cast<const uint8_t *>(header.c_str()), header.length()) &&
      reqMethod == HTTP_GET) {
    uint8_t buffer[4096];
    uint32_t remaining = contentLen;
    while (remaining) {
      const size_t want = min(static_cast<size_t>(remaining), sizeof(buffer));
      size_t length = 0;
      {
        MutexGuard lock(sdMutex, pdMS_TO_TICKS(500));
        if (lock) length = file.read(buffer, want);
      }
      if (!length || !sendDownloadBytes(fd, buffer, length)) break;
      remaining -= length;
      vTaskDelay(pdMS_TO_TICKS(1));
    }
  }
  client.stop();
}

static void downloadServerTask(void *) {
  downloadServer.begin();
  logPrint("[HTTP] download server started on port 82 (media files)");
  while (true) {
    downloadServer.handleClient();
    vTaskDelay(pdMS_TO_TICKS(5));
  }
}

""" + text[end:]
    once(
        """  downloadServer.begin();
  logPrint("[HTTP] download server started on port 82 (media files)");
}


// ====================== WebSocket Motor Control""",
        """  downloadFileMutex = xSemaphoreCreateMutex();
  if (!downloadFileMutex ||
      xTaskCreatePinnedToCore(downloadServerTask, "download", 8192, nullptr, 1,
                              nullptr, 0) != pdPASS) {
    logPrint("[HTTP] download task allocation failed");
  }
}


// ====================== WebSocket Motor Control""",
    )
    once("\n  downloadServer.handleClient();\n\n  delay(2);", "\n  delay(2);")
    return text
