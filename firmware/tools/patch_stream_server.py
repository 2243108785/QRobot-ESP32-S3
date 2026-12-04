# -*- coding: utf-8 -*-
"""把 81 口 MJPEG 从 httpd 单任务改为「每连接一个任务」的自带 TCP 服务器。

背景：IDF 4.4 的 httpd 是单任务模型，任何一个 /stream 会话只要
「TCP 还活着但对端不再读取」（笔记本休眠、进程被强杀、网卡抽风），
handler 就永远出不来，81 口从此再也发不出任何响应（连 404 都没有）。
改成 WiFiServer + 每连接一个任务后，坏客户端只会拖住它自己的任务，
新连接照常建立、照常出图。
"""



def replace_function(text, signature, new_code):
    i = text.find(signature)
    assert i >= 0, "函数未找到: %s" % signature
    j = text.find("{", i)
    depth = 0
    k = j
    while k < len(text):
        ch = text[k]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        k += 1
    assert depth == 0
    end = k + 1
    return text[:i] + new_code + text[end:]


NEW_CLIENT_TASK = r'''// ====================== 81 口 MJPEG 推流（每连接一个任务） ======================
// 为什么不用 httpd：IDF 4.4 的 httpd 只有一个任务串行处理所有会话。
// 一旦某个 /stream 会话的对端“TCP 还活着但不再读取”（笔记本休眠、进程被强杀、
// 网卡抽风），httpd_resp_send_chunk() 既不返回错误也不会退出，81 口就被永久焊死。
// 改成 WiFiServer + 每连接一个任务：坏客户端只能拖住它自己的任务，
// 新连接照常 accept、照常出图；write 超时后再把僵尸任务收掉。

// 推流期间的临时 JPEG 质量（-1 表示没有覆盖）。最后一路客户端退出时还原。

static void streamClientTask(void *arg) {
  WiFiClient *client = (WiFiClient *)arg;
  const int fd = client->fd();

  client->setNoDelay(true);

  // 先读请求行：只服务 /stream，其它路径立刻 404 关连接。
  // 这样「81 口是否还活着」可以用一次 HTTP 请求快速探测，不用等一帧图像。
  client->setTimeout(2);
  String reqLine = client->readStringUntil('\n');
  reqLine.trim();

  int sp1 = reqLine.indexOf(' ');
  String reqPath = (sp1 > 0) ? reqLine.substring(sp1 + 1) : String("");
  int sp2 = reqPath.indexOf(' ');
  if (sp2 > 0) {
    reqPath = reqPath.substring(0, sp2);
  }

  if (!reqPath.startsWith("/stream")) {
    client->print("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    client->stop();
    delete client;
    logPrintf("[STREAM] fd=%d path='%s' -> 404", fd, reqPath.c_str());
    vTaskDelete(NULL);
  }

  // 摄像头关着时明确回 503：否则客户端拿到 200 头后一帧都没有，网页看起来像卡死。
  if (!cameraOn) {
    client->print("HTTP/1.1 503 Service Unavailable\r\n"
                  "Content-Type: text/plain\r\n"
                  "Cache-Control: no-store\r\n"
                  "Connection: close\r\n"
                  "\r\n"
                  "Camera is off");
    client->stop();
    delete client;
    logPrintf("[STREAM] fd=%d camera off -> 503", fd);
    vTaskDelete(NULL);
  }

  client->setTimeout(3);   // 单位：秒。对端不读时 write 最多等 3 秒就返回短写。

  activeStreamSockfd = fd;
  activeStreamClients++;
  streamStage = 1;
  streamStageMs = millis();
  logPrintf("[STREAM] enter fd=%d clients=%d", fd, (int)activeStreamClients);
  Camera_NoteActivity();   // 有人拉流 = 正在使用摄像头

  uint32_t sessionStartMs = millis();
  uint32_t localFrameIdx = 0;

  client->print("HTTP/1.1 200 OK\r\n"
                "Content-Type: multipart/x-mixed-replace; boundary=frame\r\n"
                "Cache-Control: no-store\r\n"
                "Pragma: no-cache\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                "Connection: close\r\n"
                "\r\n");

  int loggedFrames = 0;

  // 每路推流独立限速：链路/解码跟不上时，把帧堆在 TCP 缓冲里只会表现为「周期性卡顿」。
  // 客户端可用 /stream?fps=8 指定，默认 12 帧。
  int clientFpsCap = 12;
  int fq = reqPath.indexOf("fps=");

  if (fq > 0) {
    clientFpsCap = reqPath.substring(fq + 4).toInt();

    if (clientFpsCap < 1) {
      clientFpsCap = 0;   // 0 = 不限速
    }
    if (clientFpsCap > 30) {
      clientFpsCap = 30;
    }
  }
  logPrintf("[STREAM] fd=%d fps_cap=%d", fd, clientFpsCap);

  // 每帧先拷贝到本任务自己的 PSRAM 缓冲，然后立刻把 fb 还给驱动。
  // 这样「把 30KB 写到 WiFi」这点耗时不再占着相机缓冲 —— 以前 fb 一直被持有，
  // fb_count=2 时第二帧一满相机就停摆，表现出来就是「每过几秒卡一下」。
  const size_t streamBufCap = 320 * 1024;
  uint8_t *streamBuf = (uint8_t *)ps_malloc(streamBufCap);

  if (!streamBuf) {
    streamBuf = (uint8_t *)malloc(160 * 1024);
    logPrint("[STREAM] ps_malloc failed, fallback 160KB buffer");
  }

  // 推流节奏器：用绝对时刻表。之前是「发完一帧再 sleep 剩余时间」，
  // 发送耗时一旦超过间隔（WiFi 抖动时 30KB 要 200ms+）就会连着补帧，
  // 客户端看到的就是「卡一下 → 快两帧 → 又卡」。改成每帧对齐到固定时刻，
  // 落后太多就重对时（丢帧保节奏）。
  const int effectiveCap0 = (clientFpsCap > 0) ? clientFpsCap : cameraStreamFpsCap;
  uint32_t nextFrameMs = millis();

  while (!streamStopRequested && cameraOn && client->connected()) {
    const uint32_t frameIntervalMs = (effectiveCap0 > 0) ? (1000UL / (uint32_t)effectiveCap0) : 0;
    if (frameIntervalMs > 0) {
      uint32_t nowMs = millis();
      if ((int32_t)(nextFrameMs - nowMs) > 0) {
        uint32_t waitMs = nextFrameMs - nowMs;
        if (waitMs > frameIntervalMs) waitMs = frameIntervalMs;
        vTaskDelay(pdMS_TO_TICKS(waitMs));
      }
    }

    // 会话硬上限：对端“TCP 活着但没人读”时 send 不会报错，只能靠时间兜底。
    if ((millis() - sessionStartMs) > STREAM_SESSION_MAX_MS) {
      logPrintf("[STREAM] session cap %lus reached, close fd=%d",
                (unsigned long)(STREAM_SESSION_MAX_MS / 1000), fd);
      break;
    }

    // 每 8 帧探一次对端是否已关闭（浏览器刷新 / 进程退出会立刻发 FIN）。
    // MSG_PEEK + MSG_DONTWAIT：不消费数据，只判断“可读状态”。
    if ((localFrameIdx & 0x07) == 0) {
      char probeByte;
      int pr = recv(fd, &probeByte, 1, MSG_DONTWAIT | MSG_PEEK);

      if (pr == 0 || (pr < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
        logPrintf("[STREAM] peer closed fd=%d (recv=%d errno=%d)", fd, pr, errno);
        break;
      }
    }

    camera_fb_t *fb = esp_camera_fb_get();
    streamStage = 2;
    streamStageMs = millis();
    if (!fb) {
      if (streamStopRequested || !cameraOn) {
        break;
      }

      delay(10);
      continue;
    }

    if (cameraFrameMutex) {
      xSemaphoreTake(cameraFrameMutex, portMAX_DELAY);
      updateLatestJpegBuffer(fb);
      xSemaphoreGive(cameraFrameMutex);
    }
    streamStage = 3;
    streamStageMs = millis();

    const size_t fbLen = fb->len;
    const bool useCopy = (streamBuf != NULL) && (fbLen <= streamBufCap);

    if (useCopy) {
      memcpy(streamBuf, fb->buf, fbLen);
      esp_camera_fb_return(fb);   // 立刻归还：发送期间不再占用相机缓冲
      fb = NULL;
    }

    char head[96];
    int headLen = snprintf(head, sizeof(head),
                           "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n",
                           (unsigned)fbLen);

    streamStage = 4;
    streamStageMs = millis();

    const uint32_t sendStartMs = millis();
    const uint8_t *body = useCopy ? streamBuf : (fb ? fb->buf : NULL);

    size_t w1 = client->write((const uint8_t *)head, (size_t)headLen);
    size_t w2 = (w1 == (size_t)headLen && body) ? client->write(body, fbLen) : 0;
    size_t w3 = (w2 == fbLen) ? client->write((const uint8_t *)"\r\n", 2) : 0;
    const uint32_t sendSpentMs = millis() - sendStartMs;

    streamStage = 5;
    streamStageMs = millis();
    streamFrameCounter++;
    localFrameIdx++;

    if (loggedFrames < 5) {
      loggedFrames++;
      logPrintf("[STREAM] fd=%d frame=%lu len=%u w=%u/%u/%u %lums",
                fd, (unsigned long)streamFrameCounter, (unsigned)fbLen,
                (unsigned)w1, (unsigned)w2, (unsigned)w3, (unsigned long)sendSpentMs);
    }

    // 走直发兜底路径时 fb 还持有着，这里补还；拷贝路径已经在发送前还过了。
    if (fb) {
      esp_camera_fb_return(fb);
      fb = NULL;
    }

    if (w1 != (size_t)headLen || w2 != fbLen || w3 != 2) {
      logPrintf("[STREAM] short write fd=%d (%u/%u/%u), client gone",
                fd, (unsigned)w1, (unsigned)w2, (unsigned)w3);
      break;
    }

    if (sendSpentMs > 6000) {
      logPrintf("[STREAM] send slow %lums fd=%d, client not reading",
                (unsigned long)sendSpentMs, fd);
      break;
    }

    // 推流帧率上限：本连接的 fps 参数优先，其次是全局 cameraStreamFpsCap（0=不限速）
    // 推下一帧的绝对时刻；已经落后一帧以上就从现在重新排。
    if (frameIntervalMs > 0) {
      nextFrameMs += frameIntervalMs;
      uint32_t nowMs = millis();
      if ((int32_t)(nowMs - nextFrameMs) > (int32_t)frameIntervalMs) {
        nextFrameMs = nowMs + frameIntervalMs;
      }
    }
  }

  streamStage = 0;
  streamStageMs = millis();

  if (streamBuf) {
    free(streamBuf);
    streamBuf = NULL;
  }

  client->stop();
  delete client;

  activeStreamClients--;

    if (activeStreamClients <= 0) {
    activeStreamClients = 0;
    activeStreamSockfd = -1;
    Camera_NoteActivity();   // 最后一个客户端离开，从这里开始计空闲
  }

  logPrintf("[STREAM] exit fd=%d", fd);
  vTaskDelete(NULL);
}

static void streamServerTask(void *arg) {
  streamServer.setNoDelay(true);
  streamServer.begin();

  for (;;) {
    WiFiClient client = streamServer.available();

    if (client) {
      if (activeStreamClients >= 3) {
        client.print("HTTP/1.1 503 Busy\r\nConnection: close\r\n\r\n");
        client.stop();
        continue;
      }

      WiFiClient *holder = new WiFiClient(client);

      if (!holder || xTaskCreatePinnedToCore(streamClientTask, "streamCli", 6144,
                                             (void *)holder, 2, NULL, 0) != pdPASS) {
        if (holder) {
          delete holder;
        }
        client.stop();
        logPrintf("[STREAM] create client task failed, drop connection");
      }
    }

    vTaskDelay(pdMS_TO_TICKS(20));
  }
}
'''


NEW_INIT = r'''void startCameraServer() {
  // 81 口改由 WiFiServer + 每连接一个任务提供 MJPEG（原因见 streamClientTask 注释）。
  // httpd 在这块只用 80（控制）和 82（文件下载），互不影响。
  if (!cameraStreamServerStarted) {
    cameraStreamServerStarted = true;
    xTaskCreatePinnedToCore(
      streamServerTask,
      "streamServer",
      4096,
      NULL,
      2,
      NULL,
      0
    );
  }

  logPrint("[Camera] stream server started on port 81 (per-client task)");
}
'''


NEW_CLOSE = r'''void closeActiveStreamConnection() {
  // 只用原始 shutdown 直接打断：httpd 的 trigger_close 叫不醒阻塞在 send 的会话，
  // 而我们自己的客户端任务是在 write 里等待，shutdown 会让它立刻返回短写并退出。
  int fd = activeStreamSockfd;

  if (fd >= 0) {
    shutdown(fd, SHUT_RDWR);
  }
}
'''


def apply(text):
    text = replace_function(text, "static esp_err_t stream_handler(httpd_req_t *req) {", NEW_CLIENT_TASK)
    text = replace_function(text, "void startCameraServer() {", NEW_INIT)
    text = replace_function(text, "void closeActiveStreamConnection() {", NEW_CLOSE)

    # 全局：WiFiServer 实例 + 启动标志
    old_global = "httpd_handle_t stream_httpd = NULL; // HTTP 视频流服务器句柄"
    assert text.count(old_global) == 1
    return text.replace(
    old_global,
    "httpd_handle_t stream_httpd = NULL; // 旧的图片流 httpd 句柄（已不再使用）\n"
    "// 分辨率安全切换（定义在 cameraInitialized 之后）\n"
    "bool applyCameraFramesizeSafe(int fs);\n\n"
    "\n"
    "WiFiServer streamServer(81);        // 81 口 MJPEG 服务器（每连接一个任务）\n"
    "bool cameraStreamServerStarted = false;",
    )
