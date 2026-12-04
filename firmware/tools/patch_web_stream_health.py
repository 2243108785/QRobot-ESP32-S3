"""Track each native browser MJPEG connection without comparing its pixels."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once(
        "static int streamClientFds[] = {-1, -1, -1};",
        """static int streamClientFds[] = {-1, -1, -1};
struct StreamClientHealth {
  uint64_t id;
  uint32_t frames;
  uint32_t lastFrameAt;
};
static StreamClientHealth streamClientHealth[sizeof(streamClientFds) / sizeof(streamClientFds[0])];""",
    )
    once(
        "    if (slot != fd) continue;\n    slot = -1;",
        """    if (slot != fd) continue;
    streamClientHealth[&slot - streamClientFds].id = 0;
    slot = -1;""",
    )
    once(
        "struct StreamSendProgress {",
        r"""static uint64_t parseStreamClientId(const String &value) {
  if (value.length() != 16) return 0;
  uint64_t id = 0;
  for (size_t i = 0; i < value.length(); ++i) {
    const char ch = value[i];
    uint8_t digit;
    if (ch >= '0' && ch <= '9') digit = ch - '0';
    else if (ch >= 'a' && ch <= 'f') digit = ch - 'a' + 10;
    else return 0;
    id = (id << 4) | digit;
  }
  return id;
}

static StreamClientHealth *bindStreamClientHealth(int fd, const String &path) {
  int query = path.indexOf("?stream_id=");
  if (query < 0) query = path.indexOf("&stream_id=");
  if (query < 0) return nullptr;
  const int begin = query + sizeof("?stream_id=") - 1;
  const int end = path.indexOf('&', begin);
  const uint64_t id = parseStreamClientId(end < 0 ? path.substring(begin) : path.substring(begin, end));
  if (!id) return nullptr;

  MutexGuard lock(streamClientsMutex, pdMS_TO_TICKS(20));
  if (!lock) return nullptr;
  for (int &slot : streamClientFds) {
    if (slot != fd) continue;
    StreamClientHealth &health = streamClientHealth[&slot - streamClientFds];
    __atomic_store_n(&health.frames, 0, __ATOMIC_RELAXED);
    __atomic_store_n(&health.lastFrameAt, 0, __ATOMIC_RELAXED);
    health.id = id;
    return &health;
  }
  return nullptr;
}

static void appendStreamClientHealth(String &json) {
  if (!server.hasArg("stream_id")) return;
  const uint64_t id = parseStreamClientId(server.arg("stream_id"));
  uint32_t frames = 0;
  uint32_t frameAgeMs = 0;
  bool connected = false;
  {
    MutexGuard lock(streamClientsMutex, pdMS_TO_TICKS(20));
    if (!lock) {
      json += "\"mjpeg_client\":null,";
      return;
    }
    for (const StreamClientHealth &health : streamClientHealth) {
      if (!id || health.id != id) continue;
      connected = true;
      frames = __atomic_load_n(&health.frames, __ATOMIC_ACQUIRE);
      const uint32_t lastFrameAt = __atomic_load_n(&health.lastFrameAt, __ATOMIC_RELAXED);
      if (frames) frameAgeMs = millis() - lastFrameAt;
      break;
    }
  }
  json += "\"mjpeg_client\":{\"connected\":";
  json += connected ? "true" : "false";
  json += ",\"frames\":" + String(frames) + ",\"age_ms\":";
  json += frames ? String(frameAgeMs) : "null";
  json += "},";
}

struct StreamSendProgress {""",
    )
    once(
        "  // 每路推流独立限速：",
        """  StreamClientHealth *const health = bindStreamClientHealth(fd, reqPath);

  // 每路推流独立限速：""",
    )
    once(
        """    streamStageMs = millis();
    streamLastFrameMs = streamStageMs;
    __atomic_add_fetch(&streamFrameCounter, 1, __ATOMIC_RELAXED);""",
        """    const uint32_t frameSentAt = millis();
    streamStageMs = frameSentAt;
    streamLastFrameMs = frameSentAt;
    if (health) {
      __atomic_store_n(&health->lastFrameAt, frameSentAt, __ATOMIC_RELAXED);
      __atomic_add_fetch(&health->frames, 1, __ATOMIC_RELEASE);
    }
    __atomic_add_fetch(&streamFrameCounter, 1, __ATOMIC_RELAXED);""",
    )
    once(
        r'''  json += "\"mjpeg_age_ms\":";''',
        r'''  appendStreamClientHealth(json);
  json += "\"mjpeg_age_ms\":";''',
    )
    return text


WEB_STREAM = r'''    const WEB_STREAM_IDLE_MS = 6000;
    const WEB_STREAM_OPEN_MS = 5000;
    let webStreamSession = null;
    let webStreamRetryTimer = null;
    let webStreamFailures = 0;

    function resetWebStreamSession() {
      clearTimeout(webStreamRetryTimer);
      webStreamRetryTimer = null;
      if (webStreamSession) webStreamSession.image.onload = webStreamSession.image.onerror = null;
      webStreamSession = null;
    }

    function canRetryWebStream(session) {
      return session && webStreamSession === session && cameraOn && !isPaused &&
        !cameraToggleLock && !photoStatusTimer;
    }

    function retryWebStream(session) {
      if (!canRetryWebStream(session) || webStreamRetryTimer !== null) return;
      const delay = Math.min(4000, 400 * Math.pow(2, Math.min(webStreamFailures, 4)));
      webStreamRetryTimer = setTimeout(() => {
        webStreamRetryTimer = null;
        if (!canRetryWebStream(session)) return;
        ++webStreamFailures;
        startCameraStreamConnection();
      }, delay);
    }

    function newWebStreamId() {
      const words = new Uint32Array(2);
      if (window.crypto && typeof window.crypto.getRandomValues === "function") {
        window.crypto.getRandomValues(words);
      } else {
        words[0] = Date.now();
        words[1] = Math.floor(Math.random() * 0x100000000);
      }
      if (!words[0] && !words[1]) words[1] = 1;
      return Array.from(words, word => ("00000000" + word.toString(16)).slice(-8)).join("");
    }

    function startCameraStreamConnection() {
      const image = document.getElementById("stream");
      if (!image || isPaused) return;
      resetWebStreamSession();
      const session = { id: newWebStreamId(), image, startedAt: performance.now(), hasFrames: false, failed: false };
      webStreamSession = session;
      image.onload = () => {
        if (session === webStreamSession && !session.failed) webStreamFailures = 0;
      };
      image.onerror = () => {
        if (session !== webStreamSession) return;
        session.failed = true;
        retryWebStream(session);
      };
      image.style.display = "";
      image.src = "http://192.168.4.1:81/stream?stream_id=" + session.id;
    }

    function checkWebStream(session, health) {
      if (!canRetryWebStream(session)) return;
      if (session.failed) { retryWebStream(session); return; }
      // 老固件没有单路状态，仍由 img 的 error 事件重连。
      if (!health) return;
      if (health.connected && typeof health.age_ms === "number" && health.age_ms < WEB_STREAM_IDLE_MS) {
        if (webStreamRetryTimer !== null) {
          clearTimeout(webStreamRetryTimer);
          webStreamRetryTimer = null;
        }
        session.hasFrames = true;
        webStreamFailures = 0;
      } else if (session.hasFrames || performance.now() - session.startedAt >= WEB_STREAM_OPEN_MS) {
        retryWebStream(session);
      }
    }

'''


def apply_web(html: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal html
        html = replace_once(html, old, new)

    start = html.index("    // ===== 视频流看门狗")
    end = html.index("    function waitForCameraStarted", start)
    html = html[:start] + WEB_STREAM + html[end:]
    once(
        '''          stream.src = canvas.toDataURL("image/jpeg");
          btn.innerText = "继续";''',
        '''          const snapshot = canvas.toDataURL("image/jpeg");
          resetWebStreamSession();
          webStreamFailures = 0;
          isPaused = true;
          stream.src = snapshot;
          btn.innerText = "继续";''',
    )
    once(
        '''        stream.src = "http://192.168.4.1:81/stream";
        btn.innerText = "暂停";
        btn.classList.remove("paused");
      }

      isPaused = !isPaused;''',
        '''        isPaused = false;
        if (cameraOn && !cameraToggleLock) startCameraStreamConnection();
        btn.innerText = "暂停";
        btn.classList.remove("paused");
      }''',
    )
    once(
        '''    function stopCameraStreamConnection() {
      const oldStream''',
        '''    function stopCameraStreamConnection() {
      resetWebStreamSession();
      webStreamFailures = 0;
      const oldStream''',
    )
    once(
        '''    function syncCameraState() {
      // 拍照（尤其高清）期间设备端会重建摄像头/短暂改变状态，
      // 此时若按状态去隐藏视频节点或显示遮罩，就会把冻结的帧清成黑屏，故跳过。
      if (photoStatusTimer) return;

      fetch("/camera/status?ts=" + Date.now(), { cache: "no-store" })
        .then(res => res.text())
        .then(state => {
          const st = String(state).trim().toLowerCase();
          const on = (st === "on");
          const starting = (st === "starting");''',
        '''    let cameraStatePending = false;

    function syncCameraState() {
      if (cameraStatePending || photoStatusTimer || cameraToggleLock) return;
      cameraStatePending = true;
      const session = webStreamSession;
      const path = session ? "/cam?stream_id=" + session.id : "/cam";
      const controller = typeof AbortController === "function" ? new AbortController() : null;
      const timer = controller ? setTimeout(() => controller.abort(), 1600) : null;

      return fetch(path, { cache: "no-store", signal: controller ? controller.signal : undefined })
        .then(res => {
          if (!res.ok) throw new Error("camera status");
          return res.json();
        })
        .then(state => {
          if (photoStatusTimer || cameraToggleLock || session !== webStreamSession ||
              typeof state.on !== "boolean" || state.switch_state === 1) return;
          const on = state.on;
          const starting = state.starting && !on;''',
    )
    once(
        '''            if (!on) {
              streamImg.removeAttribute("src");
              streamImg.style.display = "none";
            } else if (!streamImg.getAttribute("src")) {
              // 摄像头是开着的但没有流（例如曾被手动停流），自动补接一次
              startCameraStreamConnection();
            } else {''',
        '''            if (!on) {
              resetWebStreamSession();
              webStreamFailures = 0;
              streamImg.removeAttribute("src");
              streamImg.style.display = "none";
            } else if (!streamImg.getAttribute("src")) {
              if (!isPaused && state.initialized !== false) startCameraStreamConnection();
            } else {''',
    )
    once(
        '''              updateFocusUi({ camera_on: false });
            }
          }
        })
        .catch(() => {});
    }

    function updateFocusStatus()''',
        '''              updateFocusUi({ camera_on: false });
            }
          }
          if (on && state.initialized !== false) checkWebStream(session, state.mjpeg_client);
        })
        .catch(() => {})
        .then(() => {
          clearTimeout(timer);
          cameraStatePending = false;
        });
    }

    function updateFocusStatus()''',
    )
    once(
        '''      setInterval(syncCameraState, 5000);
      setInterval(streamWatchdog, 5000);        // 画面卡死自愈''',
        '''      setInterval(syncCameraState, 2500);''',
    )
    return html
