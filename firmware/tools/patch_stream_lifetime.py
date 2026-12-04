# -*- coding: utf-8 -*-
"""串行化推流连接注册和 JPEG 缓存访问，安全排空所有旧连接。"""


def replace_once(text: str, old: str, new: str) -> str:
    count = text.count(old)
    assert count == 1, f"[{old.splitlines()[0]}] 匹配 {count} 次（应为 1 次）"
    return text.replace(old, new, 1)


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once('volatile int activeStreamSockfd = -1;', '''static SemaphoreHandle_t streamClientsMutex = nullptr;
static int streamClientFds[] = {-1, -1, -1};
static volatile bool streamCleanupRequested = false;
void closeActiveStreamConnection();''')
    once('volatile uint32_t streamFrameCounter = 0;', '''volatile uint32_t streamFrameCounter = 0;
static volatile uint32_t streamLastFrameMs = 0;''')
    once('#define STREAM_SESSION_MAX_MS 600000UL   // 单个推流会话硬上限（10 分钟）\n', '')
    once('size_t latestJpegSize = 0;', '''size_t latestJpegSize = 0;
static size_t latestJpegCapacity = 0;''')
    once('SemaphoreHandle_t jpegMutex = NULL;', '''SemaphoreHandle_t jpegMutex = NULL;

class MutexGuard {
 public:
  explicit MutexGuard(SemaphoreHandle_t mutex, TickType_t wait = 0)
      : mutex_(mutex && xSemaphoreTake(mutex, wait) == pdTRUE ? mutex : nullptr) {}
  ~MutexGuard() { if (mutex_) xSemaphoreGive(mutex_); }
  explicit operator bool() const { return mutex_ != nullptr; }
  MutexGuard(const MutexGuard&) = delete;
  MutexGuard& operator=(const MutexGuard&) = delete;

 private:
  SemaphoreHandle_t mutex_;
};''')
    start = text.index('bool updateLatestJpegBuffer(camera_fb_t *fb) {')
    end = text.index('// ====================== 81 口 MJPEG', start)
    text = text[:start] + '''bool updateLatestJpegBuffer(camera_fb_t *fb) {
  if (!fb || !fb->len) return false;
  MutexGuard lock(jpegMutex, pdMS_TO_TICKS(100));
  if (!lock) return false;
  if (latestJpegCapacity < fb->len) {
    size_t capacity = max(fb->len, static_cast<size_t>(64 * 1024));
    uint8_t *newBuffer = static_cast<uint8_t *>(ps_malloc(capacity));
    if (!newBuffer) return false;
    free(latestJpegBuffer);
    latestJpegBuffer = newBuffer;
    latestJpegCapacity = capacity;
  }
  memcpy(latestJpegBuffer, fb->buf, fb->len);
  latestJpegSize = fb->len;
  latestJpegMs = millis();
  return true;
}


''' + text[end:]
    once('static void streamClientTask(void *arg) {', '''static bool registerStreamClient(int fd) {
  MutexGuard lock(streamClientsMutex, pdMS_TO_TICKS(100));
  if (!lock || streamStopRequested || cameraRebuilding || !cameraOn) return false;
  for (int& slot : streamClientFds) {
    if (slot == -1) {
      slot = fd;
      ++activeStreamClients;
      return true;
    }
  }
  return false;
}

static void unregisterStreamClient(int fd) {
  MutexGuard lock(streamClientsMutex, portMAX_DELAY);
  if (!lock) return;
  for (int& slot : streamClientFds) {
    if (slot != fd) continue;
    slot = -1;
    if (--activeStreamClients == 0) Camera_NoteActivity();
    break;
  }
}

struct StreamSendProgress {
  uint32_t started;
  uint32_t lastProgress;
  size_t sent;
  int socketError;
};

static constexpr size_t STREAM_PART_HEADER_BYTES = 96;
static constexpr uint32_t STREAM_NO_PROGRESS_MS = 3400;
static constexpr uint32_t STREAM_FRAME_DEADLINE_MS = 4600;
static constexpr uint32_t STREAM_WATCHDOG_MS = 6000;
static volatile uint32_t streamSendTimeouts = 0;
static volatile uint32_t streamRateReductions = 0;

static const char *sendStreamFrame(int fd, const uint8_t *data, size_t size,
                                  StreamSendProgress& progress) {
  while (size) {
    if (streamStopRequested) return "camera_change";
    const uint32_t now = millis();
    if (now - progress.lastProgress >= STREAM_NO_PROGRESS_MS) return "no_progress";
    if (now - progress.started >= STREAM_FRAME_DEADLINE_MS) return "frame_deadline";
    // select 的可写阈值可能大于实际可用空间，优先尝试写入已腾出的小段。
    const int sent = send(fd, data, size, MSG_DONTWAIT);
    if (sent > 0) {
      data += sent;
      size -= sent;
      progress.sent += sent;
      progress.lastProgress = millis();
      continue;
    }
    if (sent == 0) return "peer_closed";
    const int error = errno;
    progress.socketError = error;
    if (error != EAGAIN && error != EWOULDBLOCK && error != EINTR &&
        error != ENOMEM && error != ENOBUFS) {
      return (error == ECONNRESET || error == ECONNABORTED || error == EPIPE ||
              error == ENOTCONN) ? "peer_closed" : "send_error";
    }
    if (error == ENOMEM || error == ENOBUFS) {
      delay(20);
      continue;
    }
    fd_set writable;
    FD_ZERO(&writable);
    FD_SET(fd, &writable);
    timeval wait = {0, 40000};
    const int ready = select(fd + 1, nullptr, &writable, nullptr, &wait);
    if (ready < 0 && errno != EINTR) {
      progress.socketError = errno;
      return "select_error";
    }
    if (ready > 0) delay(2);
  }
  return nullptr;
}

static bool copyStreamFrame(uint8_t *&buffer, size_t& capacity, size_t& length,
                            uint32_t& lastFrame) {
  MutexGuard capture(cameraFrameMutex, pdMS_TO_TICKS(180));
  if (!capture || streamStopRequested) return false;
  // 多个观看端复用尚未看过的近期 JPEG，避免为每个客户端分别抢 DMA 帧。
  const uint32_t cached = latestJpegMs;
  if (!cached || cached == lastFrame || millis() - cached > 80) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) return false;
    const bool updated = updateLatestJpegBuffer(fb);
    esp_camera_fb_return(fb);
    if (!updated) return false;
  }
  MutexGuard cache(jpegMutex, pdMS_TO_TICKS(100));
  if (!cache || !latestJpegSize || latestJpegMs == lastFrame) return false;
  length = latestJpegSize;
  const size_t needed = STREAM_PART_HEADER_BYTES + length + 2;
  if (capacity < needed) {
    const size_t newCapacity = max(needed, static_cast<size_t>(64 * 1024));
    uint8_t *next = static_cast<uint8_t *>(ps_malloc(newCapacity));
    if (!next) return false;
    free(buffer);
    buffer = next;
    capacity = newCapacity;
  }
  memcpy(buffer + STREAM_PART_HEADER_BYTES, latestJpegBuffer, length);
  lastFrame = latestJpegMs;
  return true;
}

static void streamClientTask(void *arg) {''')
    start = text.index('  // 摄像头关着时明确回 503')
    end = text.index('  streamStage = 1;', start)
    text = text[:start] + r'''  // 读完 HTTP 头，避免后续 MSG_PEEK 始终读到请求头而看不到 FIN。
  uint32_t headerStart = millis();
  bool headersComplete = false;
  bool lineEmpty = true;
  while (client->connected() && millis() - headerStart < 1000) {
    int ch = client->read();
    if (ch < 0) { delay(2); continue; }
    if (ch == '\n') {
      if (lineEmpty) { headersComplete = true; break; }
      lineEmpty = true;
    } else if (ch != '\r') {
      lineEmpty = false;
    }
  }
  if (!headersComplete || streamStopRequested) {
    client->print("HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    unregisterStreamClient(fd);
    client->stop();
    delete client;
    vTaskDelete(NULL);
    return;
  }

  client->setTimeout(1);
''' + text[end:]
    once(r'''    client->print("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    client->stop();''', r'''    client->print("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    unregisterStreamClient(fd);
    client->stop();''')
    once('  int loggedFrames = 0;\n', '')
    once('  uint32_t sessionStartMs = millis();\n', '')
    start = text.index('  // 每帧先拷贝到本任务自己的 PSRAM 缓冲')
    end = text.index('    // 每 8 帧探', start)
    text = text[:start] + '''  // 归还相机帧后再写网络，慢客户端只持有自己的副本。
  size_t streamBufCap = 0;
  uint8_t *streamBuf = nullptr;
  uint32_t lastCopiedFrame = 0;

  int fpsLimit = clientFpsCap > 0 ? clientFpsCap : 12;
  if (cameraStreamFpsCap > 0) fpsLimit = min(fpsLimit, cameraStreamFpsCap);
  const int minimumFps = min(4, fpsLimit);
  int effectiveFps = min(8, fpsLimit);
  uint32_t stableSince = millis();
  uint32_t nextFrameMs = stableSince;

  while (!streamStopRequested && cameraOn && client->connected()) {
    const int32_t waitMs = static_cast<int32_t>(nextFrameMs - millis());
    if (waitMs > 0) {
      delay(min(waitMs, static_cast<int32_t>(25)));
      continue;
    }
    const uint32_t frameBeginMs = millis();

''' + text[end:]
    start = text.index('    camera_fb_t *fb = esp_camera_fb_get();\n    streamStage = 2;')
    end = text.index('    char head[96];', start)
    text = text[:start] + '''    if (streamStopRequested) break;
    size_t fbLen = 0;
    streamStage = 2;
    streamStageMs = millis();
    if (!copyStreamFrame(streamBuf, streamBufCap, fbLen, lastCopiedFrame)) {
      delay(10);
      continue;
    }
    if (streamStopRequested) break;

''' + text[end:]
    start = text.index('    char head[96];')
    end = text.index('    // 推流帧率上限', start)
    text = text[:start] + r'''    char head[STREAM_PART_HEADER_BYTES];
    const int headLen = snprintf(head, sizeof(head),
                                 "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n",
                                 (unsigned)fbLen);
    if (headLen < 1 || static_cast<size_t>(headLen) >= sizeof(head)) break;
    uint8_t *part = streamBuf + STREAM_PART_HEADER_BYTES - headLen;
    memcpy(part, head, headLen);
    memcpy(streamBuf + STREAM_PART_HEADER_BYTES + fbLen, "\r\n", 2);

    streamStage = 4;
    const uint32_t sendStartMs = millis();
    streamStageMs = sendStartMs;
    StreamSendProgress progress{sendStartMs, sendStartMs, 0, 0};
    const char *failure = sendStreamFrame(fd, part, headLen + fbLen + 2, progress);
    if (failure) {
      if (!streamStopRequested) {
        if (!strcmp(failure, "no_progress") || !strcmp(failure, "frame_deadline")) {
          __atomic_add_fetch(&streamSendTimeouts, 1, __ATOMIC_RELAXED);
        }
        logPrintf("[STREAM] send stopped fd=%d reason=%s errno=%d sent=%u jpeg=%u elapsed_ms=%lu",
                  fd, failure, progress.socketError, (unsigned)progress.sent, (unsigned)fbLen,
                  (unsigned long)(millis() - progress.started));
      }
      break;
    }

    streamStage = 5;
    streamStageMs = millis();
    streamLastFrameMs = streamStageMs;
    __atomic_add_fetch(&streamFrameCounter, 1, __ATOMIC_RELAXED);
    ++localFrameIdx;

''' + text[end:]
    start = text.index('    // 推流帧率上限', start)
    end = text.index('\n  }\n\n  streamStage = 0;', start)
    text = text[:start] + '''    const uint32_t now = millis();
    const uint32_t sendMs = now - sendStartMs;
    const uint32_t periodMs = 1000U / effectiveFps;
    const bool congested = sendMs >= max(static_cast<uint32_t>(140), periodMs);
    if (congested) {
      const int reduced = max(minimumFps, effectiveFps * 3 / 4);
      if (reduced < effectiveFps) __atomic_add_fetch(&streamRateReductions, 1, __ATOMIC_RELAXED);
      effectiveFps = reduced;
      stableSince = now;
    } else if (effectiveFps < fpsLimit && now - stableSince >= 1400) {
      ++effectiveFps;
      stableSince = now;
    }
    // 下一周期直接取最新相机帧。链路拥塞时留出间隔，恢复后也不追发旧帧。
    nextFrameMs = congested ? now + 1000U / effectiveFps : frameBeginMs + 1000U / effectiveFps;
    if (static_cast<int32_t>(nextFrameMs - now) < 0) nextFrameMs = now;
''' + text[end:]
    start = text.index('  client->stop();\n  delete client;\n\n  activeStreamClients--;')
    end = text.index('  logPrintf("[STREAM] exit fd=%d", fd);', start)
    text = text[:start] + '''  unregisterStreamClient(fd);
  client->stop();
  delete client;

''' + text[end:]
    once("    WiFiClient client = streamServer.available();", """    if (streamCleanupRequested) {
      streamCleanupRequested = false;
      closeActiveStreamConnection();
    }
    WiFiClient client = streamServer.available();""")
    once("      if (activeStreamClients >= 3) {", """      const int fd = client.fd();
      // 在启动任务前占用槽位，尚未发送完整请求头的连接也计入上限。
      if (!registerStreamClient(fd)) {""")
    once('        client.stop();\n        logPrintf("[STREAM] create client task failed, drop connection");',
         '        unregisterStreamClient(fd);\n        client.stop();\n        logPrintf("[STREAM] create client task failed, drop connection");')
    start = text.index('void closeActiveStreamConnection() {')
    end = text.index('\n// 等待 stream_handler', start)
    text = text[:start] + '''void closeActiveStreamConnection() {
  MutexGuard lock(streamClientsMutex, pdMS_TO_TICKS(100));
  if (!lock) return;
  for (int fd : streamClientFds) {
    if (fd >= 0) shutdown(fd, SHUT_RDWR);
  }
}

''' + text[end:]
    once('        int fd = activeStreamSockfd;\n', '')
    once('millis() - streamStallMs > 3000', 'millis() - streamStallMs > STREAM_WATCHDOG_MS')
    once('''          streamStallLogMs = millis();
          logPrintf("[STREAM] no frame for %lums (stage %u), force shutdown fd=%d",
                    (unsigned long)(millis() - streamStallLogMs), (unsigned)streamStage, fd);
        }
        if (fd >= 0) {
          shutdown(fd, SHUT_RDWR);
          closeActiveStreamConnection();
        }''', '''          streamStallLogMs = millis();
          logPrintf("[STREAM] no frame (stage %u), closing stream clients", (unsigned)streamStage);
        }
        streamCleanupRequested = true;''')
    once('streamStallMs = millis();   // 3 秒后再判断，避免刷屏',
         'streamStallMs = millis();   // 给各连接自己的发送截止时间留出余量')
    once('''                (int)activeStreamClients);
      closeActiveStreamConnection();
    }
  }

  lastStationCount''', '''                (int)activeStreamClients);
      streamCleanupRequested = true;
    }
  }

  lastStationCount''')
    once('  cameraFrameMutex = xSemaphoreCreateMutex();', '''  cameraFrameMutex = xSemaphoreCreateMutex();
  streamClientsMutex = xSemaphoreCreateMutex();''')
    once('  if (!cacheFresh) {\n    camera_fb_t *fb = esp_camera_fb_get();',
         '  if (!cacheFresh) {\n    MutexGuard capture(cameraFrameMutex, pdMS_TO_TICKS(100));\n'
         '    camera_fb_t *fb = capture ? esp_camera_fb_get() : nullptr;')
    once(r'''  json += "\"stream_frames\":" + String(streamFrameCounter) + ",";''', r'''  json += "\"stream_frames\":" + String(streamFrameCounter) + ",";
  json += "\"mjpeg_age_ms\":";
  json += streamFrameCounter ? String(millis() - streamLastFrameMs) : "null";
  json += ",";
  json += "\"stream_send_timeouts\":" + String(streamSendTimeouts) + ",";
  json += "\"stream_rate_reductions\":" + String(streamRateReductions) + ",";''')
    return text
