# -*- coding: utf-8 -*-
"""以旧 606 APP 页面（v1.18）为基底，最小侵入补入网页版新增功能。

策略：视觉（logo / 字号 / 按钮 / 配色 / 布局）完全不动旧页面，
只做 5 件事：
  1) <style> 追加：全屏按钮、拍照模式徽标、自检按钮、媒体行删除按钮、
     以及「视频只吃剩余高度」的兜底规则（修 #stream 被 layoutVideoSlot 搬走后撑破布局）；
  2) 拍照按钮外包 .photo-cell，插入 #btnPhotoMode 徽标；
  3) 日志区插入「自检」按钮；
  4) .left 内插入「全屏」按钮；
  5) <script> 追加：拍照模式（高清/快速）+ takePhoto 带 hq 参数、
     自检 runSelfTest、删除单个文件 deleteMediaFile（覆写 renderMediaColumn 加 ✕ 按钮）、
     全屏 toggleStreamFullscreen、推流看门狗 streamWatchdog。
"""
import argparse
from base64 import b64encode
from pathlib import Path

ANDROID_ROOT = Path(__file__).resolve().parents[1]
BASE = ANDROID_ROOT / "tools" / "index_app_base.html"
FIRMWARE_DATA = ANDROID_ROOT.parent / "firmware" / "data"
LOGO = FIRMWARE_DATA / "logo.png"
OUT_APP = ANDROID_ROOT / "app" / "src" / "main" / "assets" / "index_app.html"
OUT_DEVICE = FIRMWARE_DATA / "app.html"

# 遥控（G20 实体摇杆/按键）驱动页面控件：直接点真实按钮、拖真实滑块，
# 所以界面状态、日志、按钮高亮都和手指操作完全一致。
GEAR_SYNC_JS = r"""
<script id="gear-sync">
// ===== 开机档位对齐：页面主动向 Kotlin 要 G-S 的实际档位（不依赖指令时序）=====
(function () {
  function syncGear() {
    try {
      if (!(window.Android && typeof window.Android.getGear === "function")) return;
      var g = window.Android.getGear();
      if ((g === "hq" || g === "fast") && typeof window.rcDrive === "function") {
        window.rcDrive("photo-mode", g);
      }
    } catch (e) {}
  }
  [700, 1800, 4000, 8000].forEach(function (ms) { setTimeout(syncGear, ms); });
})();
"""

RC_DRIVE = r"""
<script id="rc-drive">
(function () {
  var ONE_BTN = {
    "vib-off": "btn-k", "photo": "btnPhoto", "video": "btnVideoToggle",
    "camera-toggle": "btnCameraPower", "pause-toggle": "btnPause", "estop": "btn-p"
  };

  function fire(el) {
    if (!el || el.disabled) return false;
    el.click();
    return true;
  }

  window.rcDrive = function (action, value) {
    try {
      if (action === "move") {
        var parts = String(value || "").split(":");
        var cmd = parts[0] || "00";
        var sp = parseInt(parts[1] || "0", 10);
        if (cmd === "00" || (/^(11|22|12|21)$/.test(cmd) && sp >= 0 && sp <= 255)) {
          sendRcMovement(cmd, sp);
        }
        return;
      }
      if (action === "vib-power" || action === "vib-on") {
        var previousPower = vibrationSlider.value;
        var power = renderVibrationPower(value);
        if (action === "vib-on") {
          if (power !== null || value == null || value === "") send("13");
        } else if (power !== null && vibrationSlider.value !== previousPower) {
          queueVibrationPower();
        }
        return;
      }
      if (action === "photo-mode") {
        if (value === "hq" || value === "fast") window.setPhotoMode(value === "hq");
        return;
      }
      if (action === "alert") { try { window.alert(value); } catch (e) {} return; }
      if (action === "res") {
        // 旋钮：up = 往列表上方（更高分辨率），down = 往下方
        var sel = document.getElementById("resolutionSelect");
        if (!sel) return;
        var idx = sel.selectedIndex + (String(value) === "up" ? -1 : 1);
        if (idx < 0 || idx >= sel.options.length) return;
        sel.selectedIndex = idx;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        return;
      }
      fire(document.getElementById(ONE_BTN[action] || ""));
    } catch (e) {}
  };
})();
</script>
"""

MOTOR_JS = r"""
    var motorWS = null;
    var wsConnected = false;
    let motionCapabilitiesKnown = false;
    let motionConnectivity = 0;
    let motionLease = false;
    let motionOrdered = false;
    let vibrationControl = false;
    let deviceRestartPending = false;
    let rcMotionCommand = "";
    let rcStickMoved = false;
    let rcMotionNeedsNeutral = false;
    let rcMotionRequest = null;
    let orderedMotionSession = null;
    let motionClaim = null;

    function cancelRcMovement(waitForNeutral = false) {
      if (waitForNeutral && rcStickMoved) rcMotionNeedsNeutral = true;
      rcMotionCommand = "";
      if (rcMotionRequest) {
        rcMotionRequest.abort();
        rcMotionRequest = null;
      }
    }

    function sendControlCommand(cmd) {
      if (deviceRestartPending && cmd !== "00" && cmd !== "33") return;
      if (sendMotorWS(cmd)) return;
      fetch("/control?cmd=" + encodeURIComponent(cmd), {
        cache: "no-store", keepalive: cmd === "00" || cmd === "33"
      })
        .then(r => r.text())
        .then(log)
        .catch(e => log("ERR: " + e));
    }

    function resetOrderedMotion(retryEmergency = true) {
      cancelRcMovement(true);
      currentDirection = "";
      const stop = orderedMotionSession && orderedMotionSession.stop;
      if (stop) stop.controller.abort();
      if (motionClaim) motionClaim.abort();
      orderedMotionSession = null;
      motionClaim = null;
      if (retryEmergency && stop && stop.command === "33") sendControlCommand("33");
    }

    function orderedPacket(session, command) {
      if (session.sequence >= 0xffffffff) {
        resetOrderedMotion();
        sendControlCommand("00");
        return null;
      }
      return "Q" + session.token + "." + (++session.sequence) + "." + command;
    }

    function orderedMotionDisconnected() {
      const session = orderedMotionSession;
      if (session && !session.stop && (rcStickMoved || currentDirection)) {
        const packet = orderedPacket(session, "00");
        if (packet) {
          sendMotorWS(packet);
          fetch("/control?cmd=" + encodeURIComponent(packet), { cache: "no-store", keepalive: true })
            .catch(() => {});
        }
      }
      resetOrderedMotion();
    }

    function motorTransportDisconnected() {
      ++motionConnectivity;
      motionCapabilitiesKnown = false;
      if (motionOrdered) orderedMotionDisconnected();
      else cancelRcMovement(true);
    }

    // WebSocket delivers a stop quickly. A duplicate on HTTP confirms the same sequence
    // before motion can resume or a later neutral packet can rearm this session.
    function stopOrderedMovement(command) {
      const session = orderedMotionSession;
      if (!session) { sendControlCommand(command); return; }
      if (command === "00" && session.stop) {
        if (session.stop.command === "33") session.neutralAfterStop = true;
        return;
      }
      if (session.stop) session.stop.controller.abort();
      session.ready = false;
      session.neutralAfterStop = false;
      if (command === "33") session.touch = null;
      const packet = orderedPacket(session, command);
      if (!packet) { sendControlCommand(command); return; }
      const controller = new AbortController();
      const stop = { controller, command };
      session.stop = stop;
      sendMotorWS(packet);
      const timeout = setTimeout(() => controller.abort(), 1600);
      fetch("/control?cmd=" + encodeURIComponent(packet), {
        cache: "no-store", signal: controller.signal, keepalive: true
      }).then(response => {
        if (!response.ok) throw new Error("HTTP " + response.status);
        if (session !== orderedMotionSession || stop !== session.stop) return;
        session.stop = null;
        if (command === "00") {
          session.ready = true;
          const touch = session.touch;
          session.touch = null;
          if (touch && Date.now() <= touch.expiresAt && !document.hidden && !deviceRestartPending &&
              sendMovementPacket(touch.command)) currentDirection = touch.direction;
        } else if (session.neutralAfterStop) stopOrderedMovement("00");
      }).catch(() => {
        if (session !== orderedMotionSession || stop !== session.stop) return;
        resetOrderedMotion(false);
        // An unsequenced stop still works if the board just rebooted or rotated the session.
        sendControlCommand(command);
      }).finally(() => clearTimeout(timeout));
    }

    function updateMotionCapabilities(state, observedSession) {
      motionCapabilitiesKnown = true;
      motionLease = state.motion_lease === true;
      vibrationControl = state.vibration_control === true;
      const next = state.motion_ordered === true && !!window.Android;
      if (next !== motionOrdered || (observedSession && observedSession === orderedMotionSession &&
          observedSession.token !== state.motion_session)) resetOrderedMotion();
      motionOrdered = next;
      if (!motionOrdered || orderedMotionSession || motionClaim || deviceRestartPending || document.hidden) return;

      const controller = new AbortController();
      motionClaim = controller;
      const timeout = setTimeout(() => controller.abort(), 1600);
      fetch("/control/session", { method: "POST", cache: "no-store", signal: controller.signal })
        .then(response => {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        }).then(result => {
          if (controller !== motionClaim || !/^[0-9a-f]{16}$/.test(result.session)) return;
          orderedMotionSession = { token: result.session, sequence: 0, ready: false, stop: null };
          if (!rcStickMoved && !rcMotionNeedsNeutral) stopOrderedMovement("00");
        }).catch(() => {}).finally(() => {
          clearTimeout(timeout);
          if (controller === motionClaim) motionClaim = null;
        });
    }

    function sendMovementPacket(command) {
      if (rcMotionRequest) return false;
      const session = orderedMotionSession;
      if (motionOrdered && (!session || !session.ready)) return false;
      const payload = motionLease || motionOrdered ? "R" + command : command;
      const packet = motionOrdered ? orderedPacket(session, payload) : payload;
      if (!packet) return false;
      if (isMotorSocketOpen()) {
        if (motionLease && motorWS.bufferedAmount > 0) return false;
        return sendMotorWS(packet);
      }
      const request = new AbortController();
      rcMotionRequest = request;
      const timeout = setTimeout(() => request.abort(), 250);
      fetch("/control?cmd=" + encodeURIComponent(packet), { cache: "no-store", signal: request.signal })
        .then(r => {
          if (r.status === 409 && session && session === orderedMotionSession && rcMotionRequest === request) {
            resetOrderedMotion();
          }
          if (!r.ok) throw new Error("HTTP " + r.status);
        }).catch(() => { if (rcMotionRequest === request) rcMotionCommand = ""; })
        .finally(() => {
          clearTimeout(timeout);
          if (rcMotionRequest === request) rcMotionRequest = null;
        });
      return true;
    }

    function sendOrderedTouch(direction, command) {
      const session = orderedMotionSession;
      if (!session) return;
      if (session.ready) {
        if (sendMovementPacket(command)) currentDirection = direction;
      } else {
        // A physical joystick still needs its own fresh neutral sample after a stop.
        // A new screen tap can rearm briefly, but never across a connection change.
        session.touch = { direction, command, expiresAt: Date.now() + 600 };
        stopOrderedMovement("00");
      }
    }

    // 每条续租都来自刚收到的 G20 样本。页面不会自行重发最后一次动作。
    function sendRcMovement(direction, speed) {
      rcStickMoved = direction !== "00";
      if (deviceRestartPending) {
        rcMotionNeedsNeutral = rcStickMoved;
        return;
      }
      if (direction === "00") {
        if (rcMotionNeedsNeutral) {
          rcMotionNeedsNeutral = false;
          if (motionOrdered && orderedMotionSession) stopOrderedMovement("00");
          return;
        }
        cancelRcMovement();
        send("00");
        return;
      }
      if (!motionCapabilitiesKnown || document.hidden || rcMotionNeedsNeutral) return;

      const command = direction + speed;
      if (!motionLease && command === rcMotionCommand) return;
      if (motionOrdered) currentDirection = "";
      if (!sendMovementPacket(command)) return;

      rcMotionCommand = command;
      currentDirection = "";
      clearTimeout(speedThrottle);
      speedThrottle = null;
      if (Number(speedSlider.value) !== speed) {
        speedSlider.value = String(speed);
        renderMotorSpeed();
      }
    }

    function send(cmd) {
      if (deviceRestartPending && cmd !== "00" && cmd !== "33") return;
      if (cmd === "00" || cmd === "33") {
        cancelRcMovement(true);
        currentDirection = "";
      } else if (/^(11|12|21|22)$/.test(cmd)) {
        if (!motionCapabilitiesKnown || document.hidden) return;
        cancelRcMovement(true);
        if (motionOrdered) {
          currentDirection = "";
          sendOrderedTouch(cmd, cmd + speedSlider.value);
          return;
        }
        currentDirection = cmd;
        cmd += speedSlider.value;
      }

      if (cmd === "13" || cmd === "31" || cmd === "33") {
        clearTimeout(vibrationThrottle);
        vibrationThrottle = null;
        vibrationActive = cmd === "13";
        if (vibrationActive) cmd += vibrationSlider.value;
      }

      if (motionOrdered && (cmd === "00" || cmd === "33")) stopOrderedMovement(cmd);
      else sendControlCommand(cmd);
    }

    window.suspendRcMotion = function () {
      if ((rcStickMoved && !rcMotionNeedsNeutral) || (motionOrdered && currentDirection)) send("00");
    };
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) window.suspendRcMotion();
    });
    window.addEventListener("pagehide", window.suspendRcMotion);
    setInterval(() => {
      if (motionOrdered && currentDirection && !deviceRestartPending && !document.hidden) {
        sendMovementPacket(currentDirection + speedSlider.value);
      }
    }, 300);

    const speedSlider = document.getElementById("speedSlider");
    let speedThrottle = null;
    function renderMotorSpeed() {
      document.getElementById("speedDisplay").textContent = speedSlider.value;
    }
    speedSlider.addEventListener("input", () => {
      renderMotorSpeed();
      if (speedThrottle || rcMotionCommand) return;
      speedThrottle = setTimeout(() => {
        speedThrottle = null;
        const val = speedSlider.value;
        sendMotorWS("S" + val);
        if (currentDirection) {
          if (motionOrdered) sendMovementPacket(currentDirection + val);
          else sendControlCommand(currentDirection + val);
        }
      }, 200);
    });

    const vibrationSlider = document.getElementById("vibrationSlider");
    const vibrationValue = document.getElementById("vibrationValue");
    let vibrationThrottle = null;
    function renderVibrationPower(value = vibrationSlider.value) {
      const text = value == null ? "" : String(value).trim();
      const numeric = Number(text);
      if (!text || !Number.isFinite(numeric)) return null;
      // 旧固件可能返回带方向符号的功率，单向滑块显示同等强度。
      const power = Math.min(255, Math.trunc(Math.abs(numeric)));
      const displayed = String(power);
      if (vibrationSlider.value !== displayed) vibrationSlider.value = displayed;
      if (vibrationValue.textContent !== displayed) vibrationValue.textContent = displayed;
      return power;
    }
    function queueVibrationPower() {
      renderVibrationPower();
      if (vibrationThrottle) return;
      vibrationThrottle = setTimeout(() => {
        vibrationThrottle = null;
        const power = vibrationSlider.value;
        if (vibrationControl) {
          sendControlCommand("V" + power);
        } else {
          sendMotorWS("V" + power);
          if (vibrationActive) sendControlCommand("13" + power);
        }
      }, 200);
    }
    vibrationSlider.addEventListener("input", queueVibrationPower);
"""

CSS = r"""
<style id="app-web-features-css">
#appOffMask { position: absolute; left: 0; right: 0; top: 38px; bottom: clamp(112px, 24vh, 176px);
  display: none; align-items: center; justify-content: center; background: #000; color: #9aa4a8;
  font-size: 18px; letter-spacing: 1px; z-index: 6; }
#appOffMask.on { display: flex; }
@media screen and (max-width: 600px) and (orientation: portrait) {
  .app-left-toolbar {
    display: grid !important;
    grid-template-columns: minmax(0, 45fr) minmax(0, 55fr);
    flex: 0 0 auto !important;
    height: auto !important;
    min-height: 0 !important;
    gap: 2px !important;
    padding: 2px !important;
  }
  .app-left-toolbar > button {
    min-width: 0 !important;
    height: 20px !important;
    min-height: 20px !important;
    padding-inline: 0 !important;
    font-size: clamp(7px, 2.1vw, 9px) !important;
    white-space: nowrap;
  }
  .app-left-toolbar > button:nth-child(1) { grid-area: 1 / 1; }
  .app-left-toolbar > button:nth-child(2) { grid-area: 2 / 1; }
  .app-left-toolbar > #btnRestartEsp32 { grid-area: 2 / 2; }
  .app-left-toolbar > .app-left-toolbar-spacer { display: none; }
  .app-left-toolbar > .app-esp32-status {
    grid-area: 1 / 2;
    min-width: 0 !important;
    overflow: hidden;
    text-overflow: ellipsis;
    padding-inline: 2px !important;
    font-size: 8px !important;
  }
}
/* 「流畅」模式按钮：开启时高亮 */
/* ===== 网页版功能所需的极少量样式，不改变旧页面的视觉基调 ===== */
.left { position: relative; }
#rcStatus { flex: 0 0 auto; padding: 2px 8px; border-radius: 10px; font-size: 11px;
  line-height: 16px; white-space: nowrap; color: #7b6a2f; background: #fdf6dd;
  border: 1px solid #e6d9a8; }
#rcStatus.ok { color: #1f6b3a; background: #e9f7ee; border-color: #b7e0c5; }
/* 遥控动作落在页面按钮上时的高亮，和手动点击的视觉反馈一致 */
.right button.rc-active, .small-btn.rc-active {
  outline: 2px solid #2f7d4f;
  outline-offset: -2px;
  box-shadow: 0 0 0 3px rgba(47,125,79,0.18);
}

/* 左列顺序固定：工具条 → 关闭提示 → 视频 → 日志。
   页面自带的 layoutVideoSlot() 会把 #stream/#cameraOffMsg 反复 appendChild 到 .left，
   DOM 顺序一变「视频区和日志区就会互换位置」，所以这里用 order 钉死。 */
.left > .app-left-toolbar { order: 0; }

/* 日志区：绝对贴底。页面自带的 layoutVideoSlot() 会把 #stream / #cameraOffMsg
   appendChild 到 .left 末尾，靠 order 排序不保险（关视频时会出现日志跑到视频上方）。
   改成绝对定位 + 容器 padding-bottom 预留位，层级关系完全不依赖 DOM 顺序。 */
.left {
  position: relative;
  padding-bottom: clamp(112px, 24vh, 176px);
  box-sizing: border-box;
}
.left > .log-section {
  position: absolute !important;
  left: 0; right: 0; bottom: 0;
  height: clamp(112px, 24vh, 176px);
  margin: 0 !important;
  order: 0 !important;
  z-index: 6;
  border-radius: 0;
}
.left > #cameraOffMsg { order: 1; }
.left > #stream { order: 2; }
.left > .log-section { order: 3; margin-top: auto; }

/* 摄像头关闭（#stream 没有 src）时，让「摄像头已关闭」占满视频区，日志仍然贴底 */
.left > #cameraOffMsg {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #9aa4a8;
}

/* 页面自带 layoutVideoSlot() 会把 #stream 搬到 .left 直接子级，
   于是 .app-left-video-area 变成空壳，仍按 flex:1 占位会把视频挤小，
   这里直接隐藏空壳，让视频吃满工具条以下的全部高度。 */
.left > .app-left-video-area { display: none !important; }
.left > #stream {
  order: 1;
  flex: 1 1 auto;
  min-height: 0;
  width: 100%;
  height: 100%;
  max-height: 100%;
  object-fit: cover;
  background: #000;
}
.left > img#stream:not([src]), canvas#stream[hidden] { display: none !important; }
#appVideoStatus {
  position: absolute;
  top: 46px;
  left: 10px;
  z-index: 5;
  padding: 3px 7px;
  border-radius: 4px;
  background: rgba(0, 0, 0, .65);
  color: #fff;
  font-size: 12px;
  pointer-events: none;
}

/* 关键：图片有 1280px 的固有宽度，会把左列 min-content 撑大、把右列挤窄，
   这里允许它收缩，左右比例维持旧页面自己的规则。 */
.left { min-width: 0; }
.left > #stream { min-width: 0; max-width: 100%; }

/* 拍照模式按钮：独立按钮，放在「帧率 / 时长」那一行末尾。
   触控目标够大（高 22px、左右 8px 内边距），不会挨着「拍照」被误触。 */
#btnPhotoMode {
  flex: 0 0 auto;
  width: auto !important;
  min-width: 0 !important;
  max-width: 68px;
  min-height: 22px;
  min-height: 22px;
  padding: 0 8px;
  font-size: 10px;
  line-height: 20px;
  white-space: nowrap;
  letter-spacing: 0;
  border-radius: 6px;
  color: #5b6b6f;
  border: 1px solid #c9d6d9;
  background: #eef3f4;
}
#btnPhotoMode.mode-hq { color: #fff; border-color: #2f7d4f; background: #2f7d4f; }

/* 参数行不换行：帧率 / 时长 / 拍照模式 三个控件挤在一行，标签与输入框横向排 */
.right .media-param-row {
  display: flex !important;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;
}
.right .media-param-row > label {
  display: flex;
  align-items: center;
  gap: 3px;
  white-space: nowrap;
  font-size: 11px;
}
.right .media-param-row input { width: 40px; }

/* 标题行左右两侧的状态文字：SD 卡容量变长时会压到中间的标题上。
   旧页有意「不截断」，但容量写满时会盖住标题，这里改成三等分网格 + 省略号，保证不重叠。 */
/* 「拍照与录像」标题必须绝对居中：标题走块级居中，两侧状态绝对定位钉边，
   这样 SD 容量、录像状态文字再长也不会把标题推偏。 */
.right .media-control-header {
  position: relative;
  display: block !important;
  text-align: center;
  min-height: 18px;
}
.right .media-control-title {
  position: static !important;
  display: block;
  margin: 0 auto;
  text-align: center;
  white-space: nowrap;
}
.right .media-title-side {
  position: absolute !important;
  top: 50%;
  transform: translateY(-50%);
  max-width: 38% !important;
  min-width: 0 !important;
  overflow: hidden !important;
  white-space: nowrap !important;
  text-overflow: ellipsis !important;
  font-size: 10.5px;
  letter-spacing: -0.2px;
}
.right .media-title-left { left: 0; right: auto; text-align: left; }
.right .media-title-right { right: 0; left: auto; text-align: right; }

/* 图像控制区标题行：两侧各一个对焦按钮，标题必须「绝对居中」——
   标题用块级居中，两侧按钮绝对定位钉在左右两端，谁显示谁隐藏都不影响标题位置。 */
.right .image-section-header {
  position: relative;
  display: block !important;
  text-align: center;
}
.right .image-section-header h3 {
  display: block;
  margin: 0 auto;
  text-align: center;
  white-space: nowrap;
}
.right .image-section-header .image-title-focus-btn {
  position: absolute !important;
  top: 50%;
  transform: translateY(-50%);
  margin: 0 !important;
}
.right .image-section-header #btnFocusOnce { left: 0; right: auto; }
.right .image-section-header #btnFocusAutoToggle { right: 0; left: auto; }

/* 「图像质量 / 分辨率」这一行：右列只有 320px，select 的最长选项会把
   「图像质量: 25」挤成两行。让标签不换行、select 可收缩。 */
.right .image-config-row {
  display: flex !important;
  align-items: center;
  gap: 6px;
}
.right .image-config-row .speed-label {
  flex: 0 0 auto;
  white-space: nowrap;
}
.right .image-config-row .voltage-display {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}
.right .image-config-row .voltage-display select {
  flex: 1 1 auto;
  min-width: 0;
  width: auto;
  max-width: 100%;
}

/* 媒体行的删除按钮 */
.media-file-row { display: flex; align-items: stretch; gap: 4px; margin-bottom: 4px; }
.media-file-row .media-link,
.media-file-row > a { flex: 1 1 auto; min-width: 0; }
.media-del-btn {
  flex: 0 0 auto;
  width: 26px;
  min-width: 26px;
  padding: 0;
  font-size: 12px;
  line-height: 1;
  color: #a33;
  border: 1px solid #e2c4c4;
  background: #fdf3f3;
  border-radius: 4px;
}
</style>
"""

JS = r"""
<script id="app-web-features-js">
/* ===== 从网页版移植来的功能（最小侵入：全部挂在 window 上覆写旧页同名函数）===== */
(function () {
  "use strict";

  /* ---------- 1. 拍照模式：高清 / 快速 ---------- */
  var photoMode = "hq";
  var savedPhotoMode = null;
  try {
    savedPhotoMode = localStorage.getItem("photoMode");
    if (savedPhotoMode === "normal" || savedPhotoMode === "hq") photoMode = savedPhotoMode;
  } catch (e) { /* 隐私模式下忽略存储 */ }

  function isHqMode() { return photoMode === "hq"; }

  function applyPhotoModeUi() {
    var btn = document.getElementById("btnPhoto");
    var modeBtn = document.getElementById("btnPhotoMode");
    var isHq = isHqMode();

    if (btn) {
      btn.title = isHq
        ? "拍照（当前：高清拍照 UXGA，约 3~5 秒）"
        : "拍照（当前：快速拍照，用当前分辨率）";
    }
    if (modeBtn) {
      modeBtn.innerText = isHq ? "\u9ad8\u6e05" : "\u5feb\u901f";
      modeBtn.title = isHq
        ? "当前：高清拍照（点击切换到快速拍照）"
        : "当前：快速拍照（点击切换到高清拍照）";
      modeBtn.classList.toggle("mode-hq", isHq);
    }
  }

  window.setPhotoMode = function (wantHq) {
    var next = wantHq ? "hq" : "normal";
    var changed = next !== photoMode;
    photoMode = next;
    if (savedPhotoMode !== next) {
      savedPhotoMode = next;
      try { localStorage.setItem("photoMode", next); }
      catch (e) { /* 存储不可用时仍更新拍照行为和界面 */ }
    }
    if (!changed) return;
    applyPhotoModeUi();
    window.log("拍照画质已切换为" + (wantHq ? "高清" : "快速"));
  };

  function cyclePhotoMode() {
    window.setPhotoMode(!isHqMode());
  }
  window.cyclePhotoMode = cyclePhotoMode;

  /* 覆写 takePhoto：加上 ?hq=1；其余（异步状态轮询、日志）沿用旧页逻辑 */
  window.takePhoto = function () {
    if (typeof cameraOn !== "undefined" && !cameraOn) {
      window.log("\u62cd\u7167\u5931\u8d25\uff1a\u6444\u50cf\u5934\u672a\u5f00\u542f");
      return;
    }

    var hq = isHqMode();
    if (hq && typeof window.log === "function") {
      // 高清拍照期间设备端会重建摄像头（流会中断），画面冻结在上一帧，不黑屏
      window.log("\u9ad8\u6e05\u62cd\u7167\u4e2d\u2026\uff08\u753b\u9762\u5df2\u51bb\u7ed3\u5728\u4e0a\u4e00\u5e27\uff0c\u62cd\u5b8c\u81ea\u52a8\u6062\u590d\uff09");
    }

    fetch("/photo" + (hq ? "?hq=1" : ""))
      .then(function (res) {
        return parseJsonOrText(res).then(function (data) { return { ok: res.ok, data: data }; });
      })
      .then(function (r) {
        if (!r.ok) throw new Error(typeof r.data === "string" ? r.data : "PHOTO_FAILED");
        var data = r.data;
        if (typeof data === "object" && data && data.status === "capturing") {
          window.log("\u6b63\u5728\u62cd\u7167...");
          startPhotoStatusPolling();
        } else if (typeof data === "object" && data && data.ok) {
          window.log("\u62cd\u7167\u5b8c\u6210: " + data.path + "\uff0c\u5927\u5c0f " + formatBytes(Number(data.size)));
          updateSDStatus();
          listPhotos(false);
        } else {
          window.log("\u62cd\u7167\u54cd\u5e94: " + String(data));
        }
      })
      .catch(function (e) {
        window.log("\u62cd\u7167\u5931\u8d25: " + e.message);
        updateSDStatus();
      });
  };

  /* ---------- 2. 删除单个文件 ---------- */
  window.deleteMediaFile = function (path) {
    var name = String(path).split("/").pop();
    if (!confirm("\u786e\u8ba4\u5220\u9664 " + name + " \u5417\uff1f\u8be5\u64cd\u4f5c\u4e0d\u53ef\u6062\u590d\u3002")) return;

    fetch("/sd/delete?path=" + encodeURIComponent(path), { method: "POST" })
      .then(function (res) {
        return parseJsonOrText(res).then(function (data) { return { ok: res.ok, data: data }; });
      })
      .then(function (r) {
        var data = r.data;
        if (!r.ok || (data && data.ok === false)) {
          throw new Error(typeof data === "string" ? data : ((data && data.error) || "DELETE_FAILED"));
        }
        window.log("\u5df2\u5220\u9664 " + name);
        if (path.startsWith("/photos/")) listPhotos(false);
        else listVideos(false);
      })
      .catch(function (e) { window.log("\u5220\u9664\u5931\u8d25: " + e.message); });
  };

  /* 覆写 renderMediaColumn：每行右侧加一个 ✕（其余结构与旧页一致） */
  var renderedMediaFiles = new Map();
  window.renderMediaColumn = function (columnId, title, files, icon) {
    var column = document.getElementById(columnId);
    if (!column) return;
    var previous = renderedMediaFiles.get(columnId);
    if (previous && previous.length === files.length && files.every(function (path, i) { return path === previous[i]; })) return;
    renderedMediaFiles.set(columnId, files);

    var target = columnId === "photoFileColumn" ? "photos" : "videos";
    if (target === "photos") photoViewerFiles = [];

    var html = mediaColumnHeader(title, target);

    if (!files || !files.length) {
      html += '<div class="media-file-empty">\u6682\u65e0' + escapeHtml(title) + "</div>";
      column.innerHTML = html;
      return;
    }

    files.forEach(function (path) {
      var name = path.split("/").pop();
      var url = "/sd/file?path=" + encodeURIComponent(path);
      var safeName = escapeHtml(name);
      var body;

      if (path.endsWith(".jpg") || path.endsWith(".jpeg")) {
        photoViewerFiles.push(url);
        body = '<button type="button" class="media-link" onclick="openPhotoViewer(\'' + url + '\',' + (photoViewerFiles.length - 1) + ')">\ud83d\udcf7 \u67e5\u770b ' + safeName + "</button>";
      } else if (path.endsWith(".avi")) {
        body = '<button type="button" class="media-link" onclick="playAviInApp(\'' + encodeURIComponent(url) + '\',\'' + encodeURIComponent(name) + '\')">\ud83c\udfac \u64ad\u653e ' + safeName + "</button>";
      } else if (path.endsWith(".mjpeg")) {
        body = '<a href="' + url + '" download="' + safeName + '">\ud83c\udfac \u4e0b\u8f7d ' + safeName + "</a>";
      } else {
        body = '<a href="' + url + '" download="' + safeName + '">' + icon + " \u4e0b\u8f7d " + safeName + "</a>";
      }

      var del = '<button type="button" class="media-del-btn" title="\u5220\u9664\u6b64\u6587\u4ef6" ' +
                'onclick="deleteMediaFile(decodeURIComponent(\'' + encodeURIComponent(path) + '\'))">\u2715</button>';

      html += '<div class="media-file-row">' + body + del + "</div>";
    });

    column.innerHTML = html;
  };

  /* ---------- 4. 推流看门狗：画面 15 秒完全不变则重连 ---------- */
  var watchStrikes = 0;
  var watchLastSig = "";
  var watchCooldownUntil = 0;

  function streamWatchdog() {
    if (window.Android || !cameraOn || isPaused || cameraToggleLock || fsSwitching) return;
    var img = document.getElementById("stream");
    if (!img || !img.naturalWidth || !img.src || img.src.indexOf("data:") === 0) {
      watchStrikes = 0; watchLastSig = ""; return;
    }
    if (Date.now() < watchCooldownUntil) return;

    try {
      var c = document.createElement("canvas");
      c.width = 32; c.height = 18;
      var x = c.getContext("2d");
      x.drawImage(img, 0, 0, 32, 18);

      var d = x.getImageData(0, 0, 32, 18).data;
      var sig = 0;
      for (var i = 0; i < d.length; i += 4) {
        sig = (sig * 31 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) | 0;
      }
      var sigText = String(sig);

      if (sigText === watchLastSig) {
        watchStrikes++;
        if (watchStrikes >= 3) {
          watchStrikes = 0;
          watchCooldownUntil = Date.now() + 30000;
          window.log("\u89c6\u9891\u6d41\u4f3c\u4e4e\u5df2\u5361\u4f4f\uff0c\u6b63\u5728\u81ea\u52a8\u91cd\u8fde\u2026");
          if (typeof startCameraStreamConnection === "function") startCameraStreamConnection();
        }
      } else {
        watchStrikes = 0;
        watchLastSig = sigText;
      }
    } catch (e) { /* 取不到像素就跳过本次检测 */ }
  }

  
// Android 浏览器可用 canvas 拉帧。APP 接收同一个 MJPEG 流，按完整帧提交画布。
// \u539f\u56e0\uff1aAndroid WebView \u5bf9 multipart/x-mixed-replace \u7684 <img> \u6ca1\u6709\u53ef\u63a7\u7684\u5e27\u8282\u594f\uff0c
// \u7f51\u7edc\u4e00\u6296\u5c31\u5806\u79ef\u6210\u6279\u5230\u8fbe \u2192 \u753b\u9762\u5361\u4e00\u4e0b\u7136\u540e\u8fde\u8df3\u3002\u81ea\u5df1\u7528 fetch \u62ff\u5355\u5e27\uff0c
// \u62ff\u4e0d\u8fc7\u6765\u5c31\u4e22\u5e27\uff0c\u8282\u594f\u5b8c\u5168\u7531\u672c\u5730\u5b9a\u65f6\u5668\u51b3\u5b9a\u3002
var canvasActive = false;
var canvasFail = 0;   // 连续拉帧失败计数（判摄像头是不是被关了）
var canvasBusy = false;
var canvasTimer = null;
var canvasEl = null;
var canvasLastFrameMs = 0;   // 最近一次真正画上屏的时间（自愈看门狗用）

function canvasEnsure() {
  var left = document.querySelector(".left");
  if (!left) return null;
  var c = document.getElementById("appCanvasStream");
  if (!c) {
    c = document.createElement("canvas");
    c.id = "appCanvasStream";
    c.style.cssText = "flex:1 1 auto;min-height:0;width:100%;max-width:100%;height:100%;background:#000;display:block";
    var ref = left.querySelector("#stream");
    if (ref && ref.parentNode === left) left.insertBefore(c, ref);
    else left.appendChild(c);
  }
  c.style.display = "block";
  canvasEl = c;
  var st = document.getElementById("stream");
  if (st) st.style.display = "none";
  return c;
}

function ensureOffMask() {
  var left = document.querySelector(".left");
  if (!left) return null;
  var el = document.getElementById("appOffMask");
  if (!el) {
    el = document.createElement("div");
    el.id = "appOffMask";
    el.textContent = "\u6444\u50cf\u5934\u5df2\u5173\u95ed";
    left.appendChild(el);
  }
  return el;
}
function setOffMask(on) {
  var el = ensureOffMask();
  if (el) el.style.display = on ? "flex" : "none";
}

function canvasDraw(bmp) {
  var c = canvasEl;
  if (!c || !bmp) return;
  var boxW = c.clientWidth || 640;
  var boxH = c.clientHeight || 360;
  var dpr = window.devicePixelRatio || 1;
  var bw = Math.round(boxW * dpr);
  var bh = Math.round(boxH * dpr);
  if (c.width !== bw || c.height !== bh) { c.width = bw; c.height = bh; }
  var ctx = c.getContext("2d");
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, c.width, c.height);

  // cover：等比放大到铺满画布，超出的部分裁掉（比例不变形，不留黑边）
  var scale = Math.max(c.width / bmp.width, c.height / bmp.height);
  var dw = bmp.width * scale;
  var dh = bmp.height * scale;
  ctx.drawImage(bmp, (c.width - dw) / 2, (c.height - dh) / 2, dw, dh);
  canvasLastFrameMs = Date.now();
}

// 有些 Android WebView 解 JPEG blob 会失败（或没有 createImageBitmap）→ 退回 <img>+objectURL
var canvasUseImg = false;
var bitmapFallbackStreak = 0;
var bitmapDecodeBusy = false;
function decodeToBitmap(blob) {
  if (canvasUseImg || bitmapDecodeBusy || typeof createImageBitmap !== "function") return decodeWithImage(blob);
  bitmapDecodeBusy = true;
  return new Promise(function (resolve, reject) {
    var expired = false;
    var timer = setTimeout(function () {
      expired = true;
      // 原生位图解码无法取消，超时后只走 Image，避免累积未结束的解码。
      canvasUseImg = true;
      reject(new Error("Bitmap decode timeout"));
    }, 1500);
    function finished() {
      clearTimeout(timer);
      bitmapDecodeBusy = false;
      return !expired;
    }
    function onFailure() {
      if (!finished()) return;
      decodeWithImage(blob).then(function (image) {
        if (++bitmapFallbackStreak >= 3) canvasUseImg = true;
        resolve(image);
      }, function (error) {
        bitmapFallbackStreak = 0;
        reject(error);
      });
    }
    try {
      createImageBitmap(blob).then(function (bitmap) {
        if (finished()) {
          bitmapFallbackStreak = 0;
          resolve(bitmap);
        } else if (bitmap.close) {
          bitmap.close();
        }
      }, onFailure);
    } catch (_) { onFailure(); }
  });
}

function decodeWithImage(blob) {
  return new Promise(function (resolve, reject) {
    var url = URL.createObjectURL(blob);
    var im = new Image();
    var timer = setTimeout(function () {
      cleanup();
      im.removeAttribute("src");
      reject(new Error("JPEG decode timeout"));
    }, 1500);
    function cleanup() {
      clearTimeout(timer);
      im.onload = im.onerror = null;
      try { URL.revokeObjectURL(url); } catch (_) {}
    }
    im.onload = function () { cleanup(); resolve(im); };
    im.onerror = function (e) { cleanup(); reject(e); };
    im.src = url;
  });
}
function canvasStep() {
  if (!canvasActive) return;
  var interval = 90;   // \u62c9\u5e27\u76ee\u6807 ~11fps
  if (!canvasBusy && cameraOn) {
    canvasBusy = true;
    fetch("/frame?ts=" + Date.now(), { cache: "no-store" })
      .then(function (r) { if (!r.ok) throw new Error("http " + r.status); return r.blob(); })
      .then(decodeToBitmap)
      .then(function (bmp) { canvasDraw(bmp); if (bmp.close) bmp.close(); })
      .catch(function () {})
      .then(function () { canvasBusy = false; });
  }
  canvasTimer = setTimeout(canvasStep, interval);
}

function startCanvasStream() {
  if (canvasActive) return;
  if (!canvasEnsure()) return;
  canvasActive = true;
  try { if (typeof stopCameraStreamConnection === "function") stopCameraStreamConnection(); } catch (e) {}
  canvasStep();
  log("[APP] \u89c6\u9891\u6539\u7528 canvas \u81ea\u62c9\u5e27\uff08\u62c9\u5f0f\u9650\u6d41\uff0c\u4e0d\u4f1a\u79ef\u538b\uff09");
}

function stopCanvasStream() {
  canvasActive = false;
  if (canvasTimer) { clearTimeout(canvasTimer); canvasTimer = null; }
  if (canvasEl) canvasEl.style.display = "none";
}

// canvas 连续 4 秒画不出新帧 → 放弃 canvas，改用 MJPEG <img> 推流（部分 ROM 上更稳）
var canvasDeadMs = 0;
function fallbackToMjpeg() {
  if (!canvasActive) return;
  try { stopCanvasStream(); } catch (e) {}
  if (canvasEl) canvasEl.style.display = "none";
  canvasDeadMs = 0;
  try { setOffMask(false); } catch (e) {}
  try { if (typeof startCameraStreamConnection === "function") startCameraStreamConnection(); } catch (e) {}
  try { log("[APP] canvas 拉帧失败，已切回 MJPEG 推流"); } catch (e) {}
}

// ===== 画面自愈：切分辨率、摄像头关->开、网络抖动之后自动重拉，不用手动刷新页面 =====
var videoRetryTimer = null;
var videoFailures = 0;
var switchAwaitingFrame = null;
function acknowledgeSwitch(id) {
  fetchCamera("/cam?ack_switch=" + id, 1800).catch(function () {});
}
function videoRestart(shouldRestart) {
  if (deviceRestartPending || videoRetryTimer || !cameraOn || isPaused || cameraToggleLock || fsSwitching) return;
  var delay = window.Android ? Math.min(1800, 150 * Math.pow(2, Math.min(videoFailures++, 4))) : 700;
  videoRetryTimer = setTimeout(function () {
    videoRetryTimer = null;
    if (deviceRestartPending || !cameraOn || isPaused || cameraToggleLock || fsSwitching) return;
    if (typeof shouldRestart === "function" && !shouldRestart()) return;
    stopAllVideo();
    canvasLastFrameMs = 0;
    startAllVideo();
  }, delay);
}

function watchMjpegImage() {
  var img = document.getElementById("stream");
  if (!img || !window.Android) return;
  img.onload = function () {
    videoFailures = 0;
    videoWatchMiss = 0;
    if (switchAwaitingFrame !== null) {
      acknowledgeSwitch(switchAwaitingFrame);
      switchAwaitingFrame = null;
    }
  };
  img.onerror = videoRestart;
}

var appVideoCanvas = null;
var appVideoContext = null;
var appVideoStatus = null;
var appVideoSession = null;
var appLastPaintMs = null;
var appVideoMetrics = null;
var appVideoReconnects = 0;
var appVideoReconnectReason = "";

// 只按连接和完整 JPEG 活动判断推流，解码过慢不应该打断仍在收帧的连接。
var APP_VIDEO_OPEN_TIMEOUT_MS = 3200;
var APP_VIDEO_READ_IDLE_MS = 2800;
var APP_VIDEO_FRAME_IDLE_MS = 4800;
var APP_VIDEO_DECODE_SAMPLES = 32;

window.getAppVideoStats = function () {
  var stats = appVideoMetrics;
  if (!stats) return null;
  var now = stats.stoppedAt === null ? performance.now() : stats.stoppedAt;
  var durationMs = Math.max(0, now - stats.startedAt);
  var decodeMs = stats.decodeMs.slice().sort(function (a, b) { return a - b; });
  function age(at) { return at === null ? null : Math.round(now - at); }
  return {
    state: appVideoSession ? (appVideoSession.endReason ? "closed" : stats.openedAt === null ? "opening" : "receiving") : "idle",
    durationMs: Math.round(durationMs),
    received: stats.received,
    drawn: stats.drawn,
    dropped: stats.dropped,
    decodeErrors: stats.decodeErrors,
    drawErrors: stats.drawErrors,
    receivedFps: durationMs > 0 ? stats.received * 1000 / durationMs : 0,
    drawnFps: durationMs > 0 ? stats.drawn * 1000 / durationMs : 0,
    decodeP95Ms: decodeMs.length ? decodeMs[Math.ceil(decodeMs.length * 0.95) - 1] : null,
    decodingAgeMs: age(stats.decodingAt),
    lastReadAgeMs: age(stats.lastReadAt),
    lastFrameAgeMs: age(stats.lastFrameAt),
    lastDrawAgeMs: age(stats.lastDrawAt),
    decoder: canvasUseImg || typeof createImageBitmap !== "function" ? "image" : "bitmap",
    reconnects: appVideoReconnects,
    reconnectReason: appVideoReconnectReason
  };
};

function prepareAppVideo() {
  if (appVideoCanvas) return;
  var img = document.getElementById("stream");
  appVideoCanvas = document.createElement("canvas");
  appVideoCanvas.id = "stream";
  appVideoCanvas.width = 1;
  appVideoCanvas.height = 1;
  appVideoContext = appVideoCanvas.getContext("2d", { alpha: false });
  appVideoCanvas.setAttribute("aria-label", img.alt);
  img.replaceWith(appVideoCanvas);
  appVideoStatus = document.createElement("span");
  appVideoStatus.id = "appVideoStatus";
  appVideoStatus.setAttribute("role", "status");
  appVideoStatus.hidden = true;
  document.querySelector(".left").appendChild(appVideoStatus);
}

function setAppVideoStatus(message) {
  if (!appVideoStatus) return;
  if (message && appVideoStatus.textContent !== message) appVideoStatus.textContent = message;
  if (appVideoStatus.hidden !== !message) appVideoStatus.hidden = !message;
}

function readMjpegParts(onFrame) {
  var decoder = new TextDecoder();
  var header = new Uint8Array(512);
  var headerSize = 0;
  var frameSize = 0;
  var partial = null;
  var filled = 0;
  return function (chunk) {
    var offset = 0;
    while (offset < chunk.length) {
      if (frameSize) {
        var take = Math.min(frameSize - filled, chunk.length - offset);
        var payload = chunk.subarray(offset, offset + take);
        if (take !== frameSize) {
          if (!partial) partial = new Uint8Array(frameSize);
          partial.set(payload, filled);
        }
        filled += take;
        offset += take;
        if (filled < frameSize) continue;
        var frame = partial || payload;
        if (frame[0] === 255 && frame[1] === 216 &&
            frame[frameSize - 2] === 255 && frame[frameSize - 1] === 217) onFrame(frame);
        frameSize = 0;
        partial = null;
        filled = 0;
        continue;
      }

      if (headerSize === header.length) throw new Error("MJPEG header too long");
      header[headerSize++] = chunk[offset++];
      if (headerSize < 4 || header[headerSize - 4] !== 13 || header[headerSize - 3] !== 10 ||
          header[headerSize - 2] !== 13 || header[headerSize - 1] !== 10) continue;
      var fields = decoder.decode(header.subarray(0, headerSize));
      if (!/^(?:\r\n)*--frame\r\n/.test(fields)) throw new Error("Invalid MJPEG boundary");
      var length = /^Content-Length:[ \t]*(\d+)[ \t]*\r?$/im.exec(fields);
      var bytes = length ? Number(length[1]) : 0;
      if (bytes < 4 || bytes > 1024 * 1024) throw new Error("Invalid MJPEG frame length");
      frameSize = bytes;
      headerSize = 0;
    }
  };
}

async function paintAppVideo(session) {
  var stats = session.metrics;
  try {
    while (session === appVideoSession && session.pending) {
      var bytes = session.pending;
      session.pending = null;
      let bitmap;
      var decoded = false;
      stats.decodingAt = performance.now();
      try {
        bitmap = await decodeToBitmap(new Blob([bytes], { type: "image/jpeg" }));
        if (session !== appVideoSession) return;
        if (!bitmap.width || !bitmap.height) throw new Error("Empty JPEG bitmap");
        decoded = true;
        stats.decodeMs.push(Math.round(performance.now() - stats.decodingAt));
        if (stats.decodeMs.length > APP_VIDEO_DECODE_SAMPLES) stats.decodeMs.shift();
        var surface = appVideoCanvas;
        if (surface.width !== bitmap.width || surface.height !== bitmap.height) {
          surface.width = bitmap.width;
          surface.height = bitmap.height;
        }
        appVideoContext.drawImage(bitmap, 0, 0);
        appLastPaintMs = stats.lastDrawAt = performance.now();
        ++stats.drawn;
        setAppVideoStatus("");
        if (switchAwaitingFrame !== null) {
          acknowledgeSwitch(switchAwaitingFrame);
          switchAwaitingFrame = null;
        }
      } catch (e) {
        if (session === appVideoSession) {
          if (decoded) ++stats.drawErrors;
          else ++stats.decodeErrors;
        }
      } finally {
        stats.decodingAt = null;
        if (bitmap && bitmap.close) bitmap.close();
      }
    }
  } finally {
    session.painting = null;
  }
}

function stopAppMjpeg() {
  clearTimeout(videoRetryTimer);
  videoRetryTimer = null;
  var session = appVideoSession;
  appVideoSession = null;
  if (session) {
    session.metrics.stoppedAt = performance.now();
    session.pending = null;
    session.controller.abort();
  }
}

function appVideoTransportReason(session, now) {
  if (session.endReason) return session.endReason;
  var stats = session.metrics;
  if (stats.openedAt === null) {
    return now - stats.startedAt >= APP_VIDEO_OPEN_TIMEOUT_MS ? "open-timeout" : "";
  }
  if (now - (stats.lastReadAt === null ? stats.openedAt : stats.lastReadAt) >= APP_VIDEO_READ_IDLE_MS) {
    return "reader-idle";
  }
  if (now - (stats.lastFrameAt === null ? stats.openedAt : stats.lastFrameAt) >= APP_VIDEO_FRAME_IDLE_MS) {
    return "frame-idle";
  }
  return "";
}

function checkAppVideoTransport(now) {
  var session = appVideoSession;
  if (!session) { videoRestart(); return; }
  if (!appVideoTransportReason(session, now)) return;
  videoRestart(function () {
    if (session !== appVideoSession) return false;
    var reason = appVideoTransportReason(session, performance.now());
    if (!reason) return false;
    ++appVideoReconnects;
    appVideoReconnectReason = reason;
    return true;
  });
}

async function receiveAppMjpeg(session) {
  var reader;
  var endReason = "stream-eof";
  var stats = session.metrics;
  try {
    var response = await fetch("http://192.168.4.1:81/stream?fps=12&t=" + Date.now(), {
      cache: "no-store", credentials: "omit", signal: session.controller.signal
    });
    if (session !== appVideoSession) return;
    if (!response.ok || !response.body) {
      endReason = "stream-response";
      return;
    }
    stats.openedAt = performance.now();
    reader = response.body.getReader();
    var consume = readMjpegParts(function (frame) {
      stats.lastFrameAt = performance.now();
      ++stats.received;
      if (session.pending) ++stats.dropped;
      session.pending = frame;
      videoFailures = 0;
    });
    while (session === appVideoSession) {
      var part = await reader.read();
      if (part.done || session !== appVideoSession) break;
      if (!part.value.length) continue;
      stats.lastReadAt = performance.now();
      consume(part.value);
      // 一批数据可能带来多张完整帧，只解码最新的一张。
      if (session.pending && !session.painting) session.painting = paintAppVideo(session);
    }
  } catch (e) { endReason = "stream-error"; }
  finally {
    if (reader) reader.releaseLock();
    if (session === appVideoSession) {
      session.endReason = endReason;
      checkAppVideoTransport(performance.now());
    }
  }
}

function startAppMjpeg() {
  if (deviceRestartPending || !cameraOn || isPaused) return;
  prepareAppVideo();
  appVideoCanvas.hidden = false;
  stopAppMjpeg();
  appVideoMetrics = {
    startedAt: performance.now(), openedAt: null, stoppedAt: null,
    lastReadAt: null, lastFrameAt: null, lastDrawAt: null, decodingAt: null,
    received: 0, drawn: 0, dropped: 0, decodeErrors: 0, drawErrors: 0, decodeMs: []
  };
  var session = { controller: new AbortController(), metrics: appVideoMetrics, endReason: "", pending: null, painting: null };
  appVideoSession = session;
  if (appLastPaintMs === null) setAppVideoStatus("视频连接中");
  receiveAppMjpeg(session);
}

window.resumeAppVideo = function () {
  if (deviceRestartPending) return;
  if (!window.appCompleteFrameVideo) {
    if (cameraOn && !isPaused && !cameraToggleLock && !fsSwitching) restartCameraStream();
    return;
  }
  checkAppVideoTransport(performance.now());
};

function watchAppVideo() {
  if (!appVideoCanvas) return;
  if (!cameraOn && !cameraToggleLock && !fsSwitching) {
    stopAppMjpeg();
    appVideoCanvas.hidden = true;
    if (appLastPaintMs !== null) appVideoCanvas.width = 1;
    appLastPaintMs = null;
    switchAwaitingFrame = null;
    setAppVideoStatus("");
    setOffMask(true);
    return;
  }
  setOffMask(false);
  if (isPaused) { setAppVideoStatus(""); return; }
  var now = performance.now();
  if (appLastPaintMs !== null && now - appLastPaintMs > 700) setAppVideoStatus("画面暂未更新");
  checkAppVideoTransport(now);
}

var videoWatchMiss = 0;
var lastMjpegFrameCount = null;
// 同一请求同步摄像头状态和设备支持的控制协议。
function pollCameraAndControls(reconcileAfterRestart) {
  if (deviceRestartPending || cameraToggleLock || fsSwitching) return;
  const observedSession = orderedMotionSession;
  const observedConnectivity = motionConnectivity;
  return fetchCamera("/cam", 1800)
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    })
    .then(function (j) {
      if (deviceRestartPending) return;
      if (observedConnectivity === motionConnectivity) updateMotionCapabilities(j, observedSession);
      setAppEsp32Status(true);
      if (cameraToggleLock || fsSwitching || typeof j.on !== "boolean") return;
      if (reconcileAfterRestart === true) {
        applyCameraPowerState(j.starting ? "starting" : j.on ? "on" : "off");
        if (j.on && !j.starting && !isPaused) startAllVideo();
        return;
      }
      if (j.starting) return;
      if (j.on !== cameraOn) {
        applyCameraPowerState(j.on ? "on" : "off");
        if (cameraOn && !isPaused) videoRestart();
        if (!cameraOn) stopAllVideo();
      } else if (window.Android && !window.appCompleteFrameVideo && cameraOn && j.initialized && !isPaused &&
                 typeof j.stream_frames === "number" &&
                 (j.mjpeg_age_ms > 6000 ||
                  (j.stream_frames === lastMjpegFrameCount && j.mjpeg_age_ms == null))) {
        videoRestart();
      }
      lastMjpegFrameCount = j.stream_frames;
    })
    .catch(function () {
      if (!deviceRestartPending) {
        if (observedConnectivity === motionConnectivity && observedSession === orderedMotionSession) {
          motorTransportDisconnected();
        }
        setAppEsp32Status(false);
      }
    });
}
window.addEventListener("load", pollCameraAndControls);
setInterval(pollCameraAndControls, window.Android ? 2400 : 4800);
setInterval(function () {
  try {
    if (window.appCompleteFrameVideo) { watchAppVideo(); return; }
    if (cameraToggleLock || fsSwitching) { videoWatchMiss = 0; return; }
    if (!cameraOn) { setOffMask(true); videoWatchMiss = 0; return; }
    setOffMask(false);
    if (isPaused) { videoWatchMiss = 0; return; }
    var now = Date.now();
    if (canvasActive) {
      // 拉帧模式下 2.5 秒没画出新帧 = 已经死了
      if (canvasLastFrameMs && now - canvasLastFrameMs < 2500) { videoWatchMiss = 0; canvasDeadMs = 0; return; }
      if (++videoWatchMiss >= 2) { videoWatchMiss = 0; videoRestart(); }
      if (canvasLastFrameMs && now - canvasLastFrameMs > 4000 && ++canvasDeadMs >= 2) { canvasDeadMs = 0; fallbackToMjpeg(); }
      return;
    }
    var im = document.getElementById("stream");
    if (im && im.naturalWidth > 0) { videoWatchMiss = 0; return; }
    if (++videoWatchMiss >= 3) { videoWatchMiss = 0; videoRestart(); }
  } catch (e) {}
}, window.Android ? 400 : 1200);

// canvas 模式下就不要再去拉 MJPEG 了，否则两路一起抢带宽、
// 而且 <img> 那一路会把画面又显示回去。
(function () {
  if (typeof startCameraStreamConnection !== "function") return;
  var orig = startCameraStreamConnection;
  startCameraStreamConnection = function () {
    if (deviceRestartPending || isPaused) return;
    if (window.appCompleteFrameVideo) { startAppMjpeg(); return; }
    if (typeof canvasActive !== "undefined" && canvasActive) return;
    watchMjpegImage();
    return orig.apply(null, arguments);
  };
  window.startCameraStreamConnection = startCameraStreamConnection;
  if (window.appCompleteFrameVideo) {
    window.stopCameraStreamConnection = stopAppMjpeg;
    window.restartCameraStream = startAppMjpeg;
    window.toggleStream = function () {
      var button = document.getElementById("btnPause");
      isPaused = !isPaused;
      button.innerText = isPaused ? "继续" : "暂停";
      button.classList.toggle("paused", isPaused);
      if (isPaused) { stopAppMjpeg(); setAppVideoStatus(""); }
      else startAppMjpeg();
    };
  }
})();


// ===== 日志只留关键信息 =====
// 设备日志很吵（每帧一行 [STREAM]、每条指令一行 [MOTOR]），这里按白名单过滤。
(function () {
  if (typeof log !== "function") return;
  var origLog = log;
  // 只丢两类噪声：逐帧推流日志、逐指令电机斜坡日志；其余全部保留
  var DROP = /^\s*\[(STREAM|MOTOR|APP|Camera|CAMERA|OV5640|OV5640_AF|BATTERY|WIFI|WEB|BLE)\]/;
  function filtered(line) {
    var t = String(line);
    if (/^\s*\[STREAM\]/i.test(t)) return false;
    if (/^\s*\[RADIO\]/i.test(t)) return false;                       // v1.69：开机那行 [RADIO] tx power 不要
    if (/^\s*\[MOTOR SPEED\]/i.test(t)) return false;                 // v1.69：[MOTOR SPEED] 125 这种不要
    if (/^\s*\[MOTOR\]/.test(t)) return !/ramp|softstart|target=/.test(t);
    if (/^\s*\[WIFI\]/i.test(t)) return /IP|192\.168/.test(t);
    if (/失败|错误|异常|超时|不足|无法/.test(t)) return true;
    return !DROP.test(t);
  }
  var wrapped = function (msg) {
    try {
      if (!filtered(msg)) return;
    } catch (e) {}
    return origLog.apply(null, arguments);
  };
  window.log = wrapped;
  try { log = wrapped; } catch (e) {}
})();

// ===== 遥控连接状态灯 =====
// 顶部不显示 RC 徽标，这里保留空实现（MainActivity 仍会调用）
window.onRcStatus = function (text) {};

// ===== 云卓 G20 遥控事件入口（由 Kotlin 侧解码后调用）=====
var rcLastMove = "";
window.onRcEvent = function (action, value) {
  try {
    action = String(action || "");
    value = String(value == null ? "" : value);
    if (action === "move") {
      var parts = value.split(":");
      var cmd = parts[0];
      if (cmd === "00") {
        if (rcLastMove === "00") return;
        rcLastMove = "00";
        fetch("/control?cmd=00", { cache: "no-store" }).catch(function () {});
        return;
      }
      var key = cmd + ":" + parts[1];
      if (key === rcLastMove) return;
      rcLastMove = key;
      fetch("/control?cmd=" + cmd + (parts[1] || ""), { cache: "no-store" }).catch(function () {});
      return;
    }
    if (action === "vib-on" || action === "vib-power" || action === "vib-off") {
      window.rcDrive(action, value);
      return;
    }
    if (action === "photo") { if (typeof takePhoto === "function") takePhoto(); return; }
    if (action === "video") {
      if (window.videoRecording) { fetch("/video/stop", { cache: "no-store" }); log("遥控：结束录像"); }
      else { fetch("/video/start", { cache: "no-store" }); log("遥控：开始录像"); }
      return;
    }
    if (action === "mode") {
      window.setPhotoMode(value !== "fast");
      return;
    }
    if (action === "estop") { fetch("/control?cmd=33", { cache: "no-store" }); log("遥控：急停"); return; }
    if (action === "info") { log(value); return; }
  } catch (e) {}
};


/* ===== 切分辨率：必须先断开推流再请求，否则设备 deinit 时还有客户端在读帧 → 卡死/重启 ===== */
var fsSwitching = false;
var pendingFramesize = null;

function usesCanvasStream() {
  return !window.Android && /Android/i.test(navigator.userAgent || "");
}

function stopAllVideo() {
  lastMjpegFrameCount = null;
  stopCanvasStream();
  try { if (typeof stopCameraStreamConnection === "function") stopCameraStreamConnection(); } catch (e) {}
}

function startAllVideo() {
  if (deviceRestartPending || !cameraOn || isPaused) return;
  try {
    if (usesCanvasStream()) startCanvasStream();
    else if (typeof startCameraStreamConnection === "function") startCameraStreamConnection();
  } catch (e) {}
}

function cameraDelay(ms) {
  return new Promise(function (resolve) { setTimeout(resolve, ms); });
}

async function fetchCamera(path, timeoutMs) {
  var ctrl = new AbortController();
  var timer = setTimeout(function () { ctrl.abort(); }, timeoutMs);
  try {
    return await fetch(path, { cache: "no-store", signal: ctrl.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function readRestartResponse(path, expectedStatus, timeoutMs, method) {
  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(), timeoutMs);
  try {
    const response = await fetch(path, { method, cache: "no-store", signal: timeout.signal });
    const text = await response.text();
    if (response.status !== expectedStatus) {
      if (method === "POST" && response.status === 404) throw new Error("当前固件不支持重启（HTTP 404）");
      if (response.status === 409 && text.trim() === "CAMERA_OR_MEDIA_BUSY") {
        throw new Error("摄像头或媒体操作进行中");
      }
      throw new Error("HTTP " + response.status + (/^[A-Z0-9_]{1,60}$/.test(text.trim()) ? " " + text.trim() : ""));
    }
    let data;
    try { data = JSON.parse(text); } catch (_) {}
    if (!data || !Number.isSafeInteger(data.boots) || data.boots < 0) throw new Error("启动次数回执无效");
    return data.boots;
  } finally {
    clearTimeout(timer);
  }
}

async function waitForDeviceReboot(previousBoots) {
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    await cameraDelay(Math.min(500, deadline - Date.now()));
    const remaining = deadline - Date.now();
    if (remaining <= 0) break;
    try {
      const boots = await readRestartResponse("/version", 200, Math.min(1600, remaining), "GET");
      if (boots > previousBoots) return;
    } catch (_) { /* 热点重启时会短暂断开 */ }
  }
  throw new Error("等待设备重新上线超时");
}

window.restartEsp32Device = async function () {
  if (deviceRestartPending) return;
  if (cameraToggleLock || fsSwitching) {
    log("摄像头操作进行中，请稍后重启");
    return;
  }
  const button = document.getElementById("btnRestartEsp32");
  const label = button.textContent;
  let accepted = false;
  deviceRestartPending = true;
  button.disabled = true;
  button.textContent = "重启中…";
  try {
    const previousBoots = await readRestartResponse("/system/restart", 202, 3500, "POST");
    accepted = true;
    cancelRcMovement(true);
    currentDirection = "";
    vibrationActive = false;
    clearTimeout(speedThrottle);
    speedThrottle = null;
    clearTimeout(vibrationThrottle);
    vibrationThrottle = null;
    clearTimeout(videoRetryTimer);
    videoRetryTimer = null;
    videoFailures = 0;
    switchAwaitingFrame = null;
    stopAllVideo();
    if (motorWS) {
      const socket = motorWS;
      motorWS = null;
      wsConnected = false;
      socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null;
      socket.close();
    }
    setAppEsp32Status(null);
    log("正在重启 ESP32…");
    await waitForDeviceReboot(previousBoots);
    setAppEsp32Status(true);
    log("ESP32 已重启");
  } catch (error) {
    const message = error.name === "AbortError" || error instanceof TypeError ? "设备未响应" : error.message;
    log((accepted ? "重启确认失败：" : "重启请求失败：") + message);
  } finally {
    deviceRestartPending = false;
    button.disabled = false;
    button.textContent = label;
    if (accepted) {
      initMotorWebSocket();
      pollCameraAndControls(true);
      initCameraConfig();
      initMotorState();
      updateBatteryStatus();
      updateSDStatus();
      initVideoConfig();
      updateVideoStatus();
      updateMediaFileLists();
    }
  }
};

window.requestCameraQuality = function (quality) {
  return retryBusyCameraRequest("/camera/config?quality=" + encodeURIComponent(quality));
};

async function retryBusyCameraRequest(path) {
  var deadline = Date.now() + 9000;
  while (true) {
    var r = await fetchCamera(path, 5000);
    if (r.status !== 409 || Date.now() >= deadline || (await r.clone().text()).trim() !== "CAMERA_BUSY") return r;
    await cameraDelay(250);
  }
}

window.requestCameraPower = function (state) {
  return retryBusyCameraRequest("/camera/power?state=" + state + "&ts=" + Date.now());
};

async function requestFramesize(fs) {
  var deadline = Date.now() + 10000;
  while (true) {
    var watchAp = window.Android ? "&watch_ap=1" : "";
    var r = await fetchCamera("/camera/config?async=1&framesize=" + fs + watchAp + "&ts=" + Date.now(), 22500);
    if (r.status === 202) return (await r.json()).switch_id;
    var text = (await r.text()).trim();
    if (r.ok) return null; // 兼容尚未升级的同步固件，以及已是目标分辨率的情况。
    if (r.status !== 409 || text !== "CAMERA_BUSY" || Date.now() >= deadline) {
      throw new Error(text || "HTTP " + r.status);
    }
    await cameraDelay(250);
  }
}

async function waitFramesize(id, fs) {
  // 严重断线时还需等软重启、Wi-Fi 重新关联及摄像头启动。
  var deadline = Date.now() + 50000;
  while (Date.now() < deadline) {
    var state = null;
    try {
      var r = await fetchCamera("/cam?ts=" + Date.now(), 1800);
      if (r.ok) state = await r.json();
    } catch (e) { /* 切换期间允许短时断连 */ }
    if (state && state.switch_id === 0 && state.initialized && state.framesize === fs) return;
    if (state && state.switch_id === id) {
      if (state.switch_state === 3) {
        if (window.Android) acknowledgeSwitch(id);
        throw new Error("设备保留原分辨率");
      }
      if (state.switch_state === 2 && state.initialized && state.framesize === fs) return;
    }
    await cameraDelay(220);
  }
  throw new Error("等待摄像头就绪超时");
}

async function switchFramesize(fs) {
  if (deviceRestartPending) return;
  if (!Number.isInteger(fs)) return;
  if (fsSwitching) { pendingFramesize = fs; return; }
  fsSwitching = true;
  var option = resolutionSelect.querySelector('option[value="' + fs + '"]');
  var label = option ? option.textContent.trim().split(" · ")[0] : String(fs);
  log("正在切换分辨率到 " + label + "…");
  try {
    var id = await requestFramesize(fs);
    if (id !== null) await waitFramesize(id, fs);
    if (id !== null && window.Android) {
      if (isPaused || !cameraOn) acknowledgeSwitch(id);
      else switchAwaitingFrame = id;
    }
    if (!isPaused) {
      if (usesCanvasStream()) stopAllVideo();
      startAllVideo();
    }
    updateFocusStatus();
    log("分辨率已切换为 " + label + (cameraOn ? "" : "（下次开启时生效）"));
  } catch (e) {
    log("切换分辨率失败: " + e.message);
    initCameraConfig();
  } finally {
    fsSwitching = false;
    var next = pendingFramesize;
    pendingFramesize = null;
    if (next !== null && next !== fs) switchFramesize(next);
  }
}

// 原来页面的 change 处理器会在推流中直接发请求，这里在捕获阶段拦下来
document.addEventListener("change", function (ev) {
  var el = ev.target;
  if (!el || el.id !== "resolutionSelect") return;
  try { ev.stopImmediatePropagation(); } catch (e) {}
  switchFramesize(parseInt(el.value, 10));
}, true);

window.switchFramesize = switchFramesize;

// ===== 遥控动作同步到页面控件（按钮高亮 / 滑块跟随）=====
window.onRcUi = function (action, value) {
  try {
    action = String(action || "");
    value = String(value == null ? "" : value);

    function byId(id) { return document.getElementById(id); }
    function mark(id, on) {
      var el = byId(id);
      if (el) el.classList.toggle("rc-active", !!on);
    }
    function clearMove() {
      ["btn-w", "btn-s", "btn-a", "btn-d"].forEach(function (id) { mark(id, false); });
    }

    if (action === "move") {
      var parts = value.split(":");
      var cmd = parts[0];
      var spd = parseInt(parts[1] || "0", 10);
      clearMove();
      if (cmd === "00") return;
      var id = { "11": "btn-w", "22": "btn-s", "12": "btn-a", "21": "btn-d" }[cmd];
      if (id) mark(id, true);
      var slider = byId("speedSlider");
      if (slider && spd > 0) {
        slider.value = spd;
        var disp = byId("speedDisplay");
        if (disp) disp.textContent = spd;
      }
      return;
    }
    if (action === "vib-on") {
      mark("btn-j", true);
      mark("btn-k", false);
      renderVibrationPower(value);
      return;
    }
    if (action === "camera-toggle") {
      setTimeout(function () {
        try { if (typeof updateCameraStatus === "function") updateCameraStatus(); } catch (e) {}
      }, 900);
      return;
    }
    if (action === "pause-toggle") {
      try { if (typeof toggleStream === "function") toggleStream(); } catch (e) {}
      return;
    }
    if (action === "vib-power") {
      renderVibrationPower(value);
      return;
    }
    if (action === "vib-off") {
      mark("btn-k", true);
      renderVibrationPower(0);
      return;
    }
    if (action === "photo") {
      var pb = byId("btnPhoto");
      if (pb) { pb.classList.add("rc-active"); setTimeout(function () { pb.classList.remove("rc-active"); }, 400); }
      return;
    }
    if (action === "video") {
      var vt = byId("btnVideoToggle");
      if (vt) { vt.classList.add("rc-active"); setTimeout(function () { vt.classList.remove("rc-active"); }, 600); }
      return;
    }
    if (action === "estop") {
      clearMove();
      mark("btn-j", false);
      return;
    }
  } catch (e) {}
};
window.clearRcUi = function () {
  try { ["btn-w", "btn-s", "btn-a", "btn-d", "btn-j", "btn-k"].forEach(function (id) {
    var el = document.getElementById(id); if (el) el.classList.remove("rc-active");
  }); } catch (e) {}
};


function boot() {
  applyPhotoModeUi();
  if (window.appCompleteFrameVideo) { startAppMjpeg(); return; }
  watchMjpegImage();
  if (!window.Android) setInterval(streamWatchdog, 5000);
  if (usesCanvasStream()) {
    setTimeout(function () {
      if (!fsSwitching && !cameraToggleLock) startAllVideo();
    }, 1200);
  }
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
else boot();
})();
</script>
"""

PHOTO_OLD = '<button type="button" class="small-btn" id="btnPhoto" onclick="takePhoto()">\u62cd\u7167</button>'
PHOTO_NEW = PHOTO_OLD  # 拍照按钮保持原样；模式切换按钮改到参数行（见 MODEBTN_OLD/MODEBTN_NEW）

MODEBTN_OLD = '<label>\u65f6\u957f/s: <input type="number" id="videoSecondsInput" min="1" max="300" value="10" /></label>'
MODEBTN_NEW = (
    MODEBTN_OLD + '\n'
    '          <button type="button" id="btnPhotoMode" onclick="cyclePhotoMode()" '
    'title="\u5207\u6362\u62cd\u7167\u6a21\u5f0f\uff08\u9ad8\u6e05 / \u5feb\u901f\uff09">\u9ad8\u6e05</button>'
)

CLEAR_BTN = '<button type="button" class="small-btn log-clear-btn app-log-clear-only" onclick="clearLog()">\u6e05\u7a7a</button>'
SELFTEST_BTN = (
    CLEAR_BTN + '\n'
    '      <button type="button" class="small-btn log-selftest-btn" onclick="runSelfTest()" '
    'title="\u8fd0\u884c\u8bbe\u5907\u81ea\u68c0">\u81ea\u68c0</button>'
)

LEFT_OPEN = '<div class="left">'
FULLSCREEN_BTN = (
    LEFT_OPEN + '\n'
    '    <button type="button" id="btnStreamFullscreen" onclick="toggleStreamFullscreen()" '
    'title="\u5168\u5c4f\u67e5\u770b\u89c6\u9891\uff08\u6309 Esc \u9000\u51fa\uff09">\u26f6 \u5168\u5c4f</button>'
)


ZIP_EXPORT_JS = r"""
    async function downloadMediaZip() {
      const nativeDownloader = window.Android;
      if (nativeDownloader && typeof nativeDownloader.isMediaZipDownloadActive === "function" &&
          nativeDownloader.isMediaZipDownloadActive()) return;
      const btn = document.getElementById("btnPackageDownload");
      if (btn && btn.disabled) return;
      if (!confirm("确定要生成并下载压缩包吗？")) return;

      if (btn) btn.disabled = true;

      const zipErrors = {
        SD_NOT_READY: "存储卡未就绪",
        VIDEO_RECORDING: "录像结束后才能打包",
        ZIP_VIDEO_RECORDING: "录像结束后才能打包",
        ZIP_NOT_READY: "压缩包暂未就绪，请稍后重试",
        ZIP_SD_BUSY: "存储卡正忙，请稍后重试",
        ZIP_SD_READ_FAILED: "读取存储卡失败",
        ZIP_SD_WRITE_FAILED: "写入压缩包失败，请检查存储卡空间",
        ZIP_NO_SPACE: "存储卡空间不足",
        ZIP_TOO_LARGE: "媒体文件超过压缩包大小限制",
        ZIP_SD_PUBLISH_FAILED: "保存压缩包失败",
        ZIP_GENERATION_STALLED: "生成压缩包长时间无进展",
        ZIP_GENERATION_FAILED: "设备未能生成压缩包",
      };

      async function fetchZipInfo(url, method = "GET") {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 4000);
        try {
          const res = await fetch(url, {method, cache: "no-store", signal: controller.signal});
          if (!res.ok) {
            const code = method === "HEAD" ? "" : await res.text();
            throw new Error(zipErrors[code] || "设备返回 HTTP " + res.status);
          }
          const isZip = (res.headers.get("Content-Type") || "").includes("application/zip");
          if (method === "HEAD") {
            if (!isZip) throw new Error("设备未返回压缩包");
            return {ready: true};
          }
          if (isZip) {
            // 旧固件在缓存已就绪时直接返回 ZIP。停止读取这次响应，交给正式下载。
            if (res.body) await res.body.cancel();
            return {ready: true};
          }
          return await res.json();
        } finally {
          clearTimeout(timer);
        }
      }

      try {
        const legacyUrl = "/sd/export?download=1";
        let info = await fetchZipInfo("/sd/export?start=1");
        if (!info.ready) log("正在生成媒体压缩包...");
        let deadline = performance.now() + 180000;
        let lastStatusAt = performance.now();
        let lastBytes = null;
        let lastScanned = 0;
        let lastProgress = 0;
        while (!info.ready) {
          if (info.error) throw new Error(zipErrors[info.error] || zipErrors.ZIP_GENERATION_FAILED);
          const now = performance.now();
          const bytes = info.processed_bytes;
          const scanned = info.scanned_entries;
          if (Number.isSafeInteger(scanned) && scanned > lastScanned) {
            lastScanned = scanned;
            deadline = now + 75000;
          }
          if (Number.isSafeInteger(bytes) && bytes >= 0 && (lastBytes === null || bytes > lastBytes)) {
            lastBytes = bytes;
            deadline = now + 75000;
          }
          if (now >= deadline) {
            throw new Error(lastBytes === null ? "等待生成压缩包超时" : zipErrors.ZIP_GENERATION_STALLED);
          }
          const progress = Math.min(80, Math.floor(info.progress / 20) * 20);
          if (progress > lastProgress) {
            lastProgress = progress;
            log("压缩包生成进度：" + progress + "%");
          }
          await new Promise(resolve => setTimeout(resolve, 1200));
          try {
            info = await fetchZipInfo("/sd/export/status");
            lastStatusAt = performance.now();
          } catch (error) {
            const interrupted = error.name === "AbortError" || error instanceof TypeError;
            if (!interrupted || performance.now() - lastStatusAt >= 20000) throw error;
          }
        }

        const zipUrl = info.download_url || legacyUrl;
        if (nativeDownloader && typeof nativeDownloader.downloadAndExtractZip === "function") {
          log("开始下载媒体压缩包...");
          nativeDownloader.downloadAndExtractZip(zipUrl);
          return;
        }

        const link = document.createElement("a");
        if (info.download_url) {
          // 独立下载服务返回附件头，浏览器可直接写入文件。
          await fetchZipInfo(zipUrl, "HEAD");
          link.href = zipUrl;
        } else {
          // 旧固件的控制服务只支持 GET。
          const res = await fetch(zipUrl, {cache: "no-store"});
          if (!res.ok || !(res.headers.get("Content-Type") || "").includes("application/zip")) {
            throw new Error("设备未返回压缩包");
          }
          const objectUrl = URL.createObjectURL(await res.blob());
          link.href = objectUrl;
          setTimeout(() => URL.revokeObjectURL(objectUrl), 60000);
        }
        link.download = "media.zip";
        document.body.appendChild(link);
        link.click();
        link.remove();
        log("已交给浏览器下载媒体压缩包");
      } catch (error) {
        log("打包下载失败：" + (error.name === "AbortError" ? "设备响应超时" : error.message));
      } finally {
        if (btn) btn.disabled = false;
      }
    }
"""


def patch_once(text, old, new, tag):
    n = text.count(old)
    assert n == 1, "[%s] \u5339\u914d %d \u6b21\uff08\u5e94\u4e3a 1 \u6b21\uff09" % (tag, n)
    return text.replace(old, new)


def main(write=False, app_only=False):
    html = BASE.read_text(encoding="utf-8")
    src_bytes = len(html.encode("utf-8"))
    logo_img = '<img src="/logo.png" alt="QRobot" class="top-image" />'
    embedded_logo = b64encode(LOGO.read_bytes()).decode("ascii")
    html = patch_once(html, logo_img, logo_img.replace("/logo.png", "data:image/png;base64," + embedded_logo),
                      "embed shared QRobot wordmark")

    zip_start = html.index("    async function downloadMediaZip() {")
    zip_end = html.index("    function clearMediaDir(target) {", zip_start)
    html = html[:zip_start] + ZIP_EXPORT_JS.strip("\n") + "\n\n" + html[zip_end:]

    refresh_button = '<button type="button" onclick="refreshPage()">刷新页面</button>'
    html = patch_once(
        html,
        refresh_button,
        refresh_button + '\n'
        '      <button type="button" id="btnRestartEsp32" onclick="restartEsp32Device()">重启 ESP32</button>',
        "append the ESP32 restart button immediately after page refresh",
    )
    html = patch_once(
        html,
        'function refreshPage(){\n  log("正在刷新页面连接...");',
        'function refreshPage(){\n  if (deviceRestartPending) return;\n  log("正在刷新页面连接...");',
        "keep page refresh paused during device reboot",
    )
    html = patch_once(
        html,
        '    function toggleCameraPower() {\n      if (cameraToggleLock) return;',
        '    function toggleCameraPower() {\n      if (deviceRestartPending || cameraToggleLock) return;',
        "avoid issuing camera power commands during device reboot",
    )
    html = patch_once(
        html,
        '''    function initCameraPowerState() {
      fetch("/camera/status")
        .then(res => res.text())
        .then(state => {
          const cameraState = state.trim().toLowerCase();
          cameraOn = (cameraState === "on");

          const btn = document.getElementById("btnCameraPower");

          if (cameraState === "starting") {
            btn.innerText = "启动中...";
            btn.disabled = true;
            cameraToggleLock = true;
            waitForCameraStarted();
          } else {
            btn.disabled = false;
            btn.innerText = cameraOn ? "关闭" : "开启";
            btn.classList.toggle("paused", !cameraOn);
          }

          document.getElementById("cameraOffMsg").style.display = cameraOn ? "none" : "block";

          if (cameraOn) {
            updateFocusStatus();
          } else {
            updateFocusUi({ camera_on: false });
          }
        })
        .catch(() => log("无法获取摄像头状态"));
    }''',
        '''    function applyCameraPowerState(state) {
      if (deviceRestartPending) return;
      const cameraState = state.trim().toLowerCase();
      cameraOn = (cameraState === "on");
      const btn = document.getElementById("btnCameraPower");
      if (cameraState === "starting") {
        btn.innerText = "启动中...";
        btn.disabled = true;
        cameraToggleLock = true;
        waitForCameraStarted();
      } else {
        btn.disabled = false;
        btn.innerText = cameraOn ? "关闭" : "开启";
        btn.classList.toggle("paused", !cameraOn);
      }

      document.getElementById("cameraOffMsg").style.display = cameraOn ? "none" : "block";
      if (cameraOn) updateFocusStatus();
      else updateFocusUi({ camera_on: false });
    }

    function initCameraPowerState() {
      return fetch("/camera/status")
        .then(res => res.text())
        .then(applyCameraPowerState)
        .catch(() => log("无法获取摄像头状态"));
    }''',
        "reuse the camera power display when the ESP32 comes back online",
    )

    html = patch_once(
        html,
        '<input type="range" min="-255" max="255" id="vibrationSlider"',
        '<input type="range" min="0" max="255" id="vibrationSlider"',
        "振动强度范围 0–255",
    )
    html = patch_once(
        html,
        '''        .then(val => {
          const power = parseInt(val, 10);

          if (!isNaN(power)) {
            vibrationSlider.value = power;
            vibrationValue.innerText = power;
          }
        });''',
        '        .then(val => renderVibrationPower(val));',
        "初始化时归一化旧固件的振动强度",
    )

    # 拍照模式切换按钮：从「拍照按钮右上角的小徽标」搬到参数行，改成独立可控大小的按钮，
    # 避免触屏点它时误触到旁边的「拍照」。
    html = patch_once(html, MODEBTN_OLD, MODEBTN_NEW, "\u62cd\u7167\u6a21\u5f0f\u6309\u94ae\u642c\u5230\u53c2\u6570\u884c")

    # 工具栏加一个 RC 状态灯：遥控器有没有连上、在不在读通道，一眼能看到
    _rc_old = '<div id="appEsp32Status" class="app-esp32-status">ESP32: \u68c0\u6d4b\u4e2d</div>'
    # 顶部不再显示 RC 状态徽标（遥控状态只在日志里体现）
    html = patch_once(html, _rc_old, _rc_old, "rc status lamp (removed)")

    # 同一录像的 WebSocket 推送与 HTTP 回执使用相同的文件键。
    html = patch_once(
        html,
        '      el.innerText += text + "\\n";',
        r'''      const recording = /^录像完成[:：]\s*(\/videos\/[^\s,，]+)/.exec(text);
      const line = text + "\n";
      if (recording && completedRecordings.has(recording[1])) return;
      if (!recording && el.lastChild && el.lastChild.nodeValue === line) return;
      if (recording) {
        completedRecordings.add(recording[1]);
        if (completedRecordings.size > 32) completedRecordings.delete(completedRecordings.values().next().value);
      }
      el.append(line);
      if (el.childNodes.length > 200) el.firstChild.remove();''',
        "append and deduplicate logs",
    )
    html = patch_once(
        html,
        '    let lastLogLength = 0;',
        '    const completedRecordings = new Set();',
        "recording log keys",
    )
    html = patch_once(
        html,
        '      const videoResult = parseVideoRecordLine(text);',
        r'''      const recordingStarted = /^\[VIDEO\] recording started: file=(\/videos\/[^\s,]+)/.exec(text);
      if (recordingStarted) completedRecordings.delete(recordingStarted[1]);
      const videoResult = parseVideoRecordLine(text);''',
        "allow a reused recording filename after a new start",
    )
    html = patch_once(
        html,
        '          if (typeof data === "object" && data.ok) {\n            log("已清空" + label',
        '          if (typeof data === "object" && data.ok) {\n'
        '            if (target === "videos") completedRecordings.clear();\n'
        '            log("已清空" + label',
        "reset recording keys when clearing videos",
    )
    html = patch_once(html, '      lastLogLength = 0;\n', '', "clear log length")
    html = patch_once(html, '<div id="log">正在加载日志...</div>', '<div id="log"></div>', "initial log")
    html = patch_once(
        html,
        '          el.innerText = filterStartupLogs(data);\n'
        '          el.scrollTop = el.scrollHeight;\n'
        '          lastLogLength = el.innerText.length;',
        r'''          const live = new Set(el.textContent.trim().split("\n"));
          const history = filterStartupLogs(data).split("\n")
            .filter(line => line.trim() && !live.has(line) && !/^\s*\[VIDEO\]/.test(line));
          if (history.length) el.prepend(history.join("\n") + "\n");
          el.scrollTop = el.scrollHeight;''',
        "keep live logs during history loading",
    )
    html = patch_once(
        html,
        '      fetch("/video/stop")\n'
        '        .then(res => parseJsonOrText(res).then(data => ({ ok: res.ok, data })))\n'
        '        .then(({ ok, data }) => {\n'
        '          if (!ok) throw new Error(typeof data === "string" ? data : "VIDEO_STOP_FAILED");',
        '      fetch("/video/stop")\n'
        '        .then(res => parseJsonOrText(res).then(data => ({ ok: res.ok, data })))\n'
        '        .then(({ ok, data }) => {\n'
        '          if (!ok) throw new Error(typeof data === "string" ? data : "VIDEO_STOP_FAILED");\n'
        '          if (data && data.ok && data.file) {\n'
        '            reportRecordingComplete(data.file, data.bytes, data.elapsed_ms, data.actual_fps);\n'
        '          }',
        "manual recording completion fallback",
    )
    html = patch_once(
        html,
        '''                const reasonText = data.stop_reason === "duration reached"
                  ? "达到设定时长"
                  : data.stop_reason;

                log("录像完成: " + data.last_file +
                    "，大小" + formatBytes(Number(data.last_bytes)) +
                    "，时间" + Number((data.last_elapsed_ms || 0) / 1000).toFixed(1) + "s" +
                    "，实际帧率" + Number(data.last_actual_fps || 0).toFixed(1) + "FPS");''',
        '''                reportRecordingComplete(data.last_file, data.last_bytes,
                                        data.last_elapsed_ms, data.last_actual_fps);''',
        "automatic recording completion fallback",
    )
    html = patch_once(
        html,
        '    function stopVideo() {',
        '''    function reportRecordingComplete(file, bytes, elapsedMs, fps) {
      if (!file) return;
      log("录像完成: " + file + "，大小" + formatBytes(Number(bytes || 0)) +
          "，时间" + (Number(elapsedMs || 0) / 1000).toFixed(1) + "s" +
          "，实际帧率" + Number(fps || 0).toFixed(2) + "FPS");
    }

    function stopVideo() {''',
        "format recording completion",
    )

    motor_start = html.index("    function send(cmd) {")
    motor_end = html.index("/* =========================================================\n       11. 摄像头", motor_start)
    html = html[:motor_start] + MOTOR_JS.lstrip("\n") + html[motor_end:]
    html = patch_once(
        html,
        '''function sendMotorWS(cmd) {
      if (motorWS && wsConnected) {''',
        '''function isMotorSocketOpen() {
      return motorWS && wsConnected && motorWS.readyState === WebSocket.OPEN;
    }

    function sendMotorWS(cmd) {
      if (deviceRestartPending && cmd !== "00" && cmd !== "33") return false;
      if (isMotorSocketOpen()) {''',
        "fall back to HTTP when the control socket is closing",
    )
    html = patch_once(
        html,
        'function initMotorWebSocket() {\n      try {',
        '''function initMotorWebSocket() {
      if (deviceRestartPending || (motorWS && motorWS.readyState !== WebSocket.CLOSED)) return;
      try {''',
        "reconnect the motor socket after reboot without duplicate connections",
    )
    html = patch_once(
        html,
        '''        motorWS.onclose = () => {
          wsConnected = false;''',
        '''        motorWS.onclose = () => {
          wsConnected = false;
          motorTransportDisconnected();''',
        "drop obsolete movement on socket close",
    )

    # refreshLogs 一次性填充 + filterStartupLogs 去掉推流噪声
    html = patch_once(
        html,
        '    function refreshLogs() {\n',
        '    function refreshLogs() {\n'
        '      // 首次启动把设备历史日志拉一遍即可；之后再拉会整段覆盖，\n'
        '      // 把遥控器/界面产生的实时日志冲掉。\n'
        '      if (window.__logBootFilled) return;\n'
        '      window.__logBootFilled = true;\n',
        "refreshLogs once",
    )
    html = patch_once(
        html,
        '      return text\n        .split("\\n")\n        .filter(line => !hidden.some(key => line.includes(key)))',
        '      return text\n        .split("\\n")\n'
        '        .filter(line => !/^\\s*\\[STREAM\\]/.test(line))\n'
        '        .filter(line => {\n'
        '          if (/^\\s*\\[STREAM\\]/.test(line)) return false;\n'
        '          if (/^\\s*\\[RADIO\\]/i.test(line)) return false;\n'
        '          if (/^\\s*\\[MOTOR SPEED\\]/i.test(line)) return false;\n'
        '          if (/^\\s*\\[MOTOR\\]/.test(line)) return !/ramp|softstart|target=/.test(line);\n'
        '          if (/^\\s*\\[WIFI\\]/.test(line)) return /IP|192\\.168/.test(line);\n'
        '          if (/\\u5931\\u8d25|\\u9519\\u8bef|\\u8d85\\u65f6|ERROR/.test(line)) return true;\n'
        '          return !/^\\s*\\[(APP|Camera|CAMERA|OV5640|OV5640_AF|BATTERY|WEB|BLE)\\]/.test(line);\n'
        '        })\n'
        '        .filter(line => !hidden.some(key => line.includes(key)))',
        "startup filter noise",
    )

    # 日志精简 + 把 log 暴露给外部（Kotlin 的 RC 日志要靠 window.log 才进得来）
    html = patch_once(
        html,
        '      if (!text.trim()) return;\n',
        '      if (!text.trim()) return;\n'
        '      // WebSocket 一次会推多行：逐行剥离推流噪声，[MOTOR] 只保留「方向变化」那一行\n'
        '      if (text.indexOf("[STREAM]") >= 0 || text.indexOf("[MOTOR]") >= 0 || text.indexOf("\\n") >= 0) {\n'
        '        text = text.split("\\n").filter(function (l) {\n'
        '          if (/^\\s*\\[STREAM\\]/.test(l)) return false;\n'
        '          var KEEP = /(\\[VIDEO\\] stopped|\\[VIDEO\\] started|\\[PHOTO\\] saved|\\[SD\\]|\\[SELFTEST\\]|\\u5931\\u8d25|\\u9519\\u8bef|\\u8d85\\u65f6|Error|ERROR|ERR)/;\n'
        '          if (/^\\s*\\[RADIO\\]/i.test(l)) return false;\n'
        '          if (/^\\s*\\[MOTOR SPEED\\]/i.test(l)) return false;\n'
        '          if (/^\\s*\\[MOTOR\\]/.test(l)) return !/ramp|softstart|target=/.test(l);   // 保留方向+speed，丢掉斜坡细节\n'
        '          if (/^\\s*\\[WIFI\\]/.test(l)) return /IP|192\\.168/.test(l);              // 只留「IP=...」这类连接信息\n'
        '          if (KEEP.test(l)) return true;\n'
        '          var DROP = /^\\s*\\[(STREAM|MOTOR|APP|Camera|CAMERA|OV5640|OV5640_AF|BATTERY|WIFI|WEB|BLE)\\]/;\n'
        '          if (DROP.test(l)) return false;\n'
        '          return true;\n'
        '        }).join("\\n");\n'
        '        if (!text.trim()) return;\n'
        '      }\n',
        "log noise filter",
    )
    html = patch_once(
        html,
        '    function clearLog() {',
        '    // 外部（Kotlin / 调试）只能通过 window.log 调页面内部的 log\n'
        '    window.log = log;\n'
        '    window.qlLog = log;\n\n'
        '    function clearLog() {',
        "expose log",
    )

    # 推流地址按模式带不同的帧率上限：
    # 流畅（VGA 640x480，单帧 ~16KB）可以 12fps；高清（HD 1280x720，单帧 ~29KB）只能 6fps，
    # 因为本机 AP 实测带宽上限 ~200KB/s，超了就积压、表现为卡顿。
    html = patch_once(
        html,
        '    qualitySlider.addEventListener("input", () => {\n'
        '      const q = qualitySlider.value;\n'
        '      qualityValue.innerText = q;\n\n'
        '      fetch("/camera/config?quality=" + q)\n'
        '        .then(refreshLogs)\n'
        '        .catch(e => log("画质设置失败: " + e));\n'
        '    });',
        '    qualitySlider.addEventListener("input", () => { qualityValue.innerText = qualitySlider.value; });\n'
        '    let qualityRequests = Promise.resolve();\n'
        '    qualitySlider.addEventListener("change", () => {\n'
        '      const q = qualitySlider.value;\n'
        '      qualityRequests = qualityRequests.then(async () => {\n'
        '        if (q !== qualitySlider.value) return;\n'
        '        const r = await window.requestCameraQuality(q);\n'
        '        if (!r.ok) throw new Error((await r.text()) || "HTTP " + r.status);\n'
        '      }).catch(e => {\n'
        '        if (q !== qualitySlider.value) return;\n'
        '        log("画质设置失败：" + e.message);\n'
        '        initCameraConfig();\n'
        '      });\n'
        '    });',
        "图像质量在滑块确认后提交",
    )
    html = patch_once(
        html,
        '          qualitySlider.value = cfg.quality || 10;\n'
        '          qualityValue.innerText = cfg.quality || 10;',
        '          qualitySlider.value = cfg.quality == null ? 10 : cfg.quality;\n'
        '          qualityValue.innerText = qualitySlider.value;',
        "图像质量允许 0",
    )
    html = patch_once(
        html,
        '      fetch("/camera/power?state=" + newState + "&ts=" + Date.now(), {\n'
        '        cache: "no-store"\n'
        '      })',
        '      window.requestCameraPower(newState)',
        "摄像头忙时短暂重试",
    )
    html = patch_once(
        html,
        "    function updateFocusUi(data) {\n",
        "    function updateFocusUi(data) {\n"
        "      if (data && data.busy && data.camera_on) {\n"
        "        setFocusControlsEnabled(false);\n"
        "        return;\n"
        "      }\n",
        "重建时保留对焦按钮",
    )
    html = patch_once(
        html,
        '<img id="stream" src="http://192.168.4.1:81/stream" alt="Camera Stream" crossorigin="anonymous" />',
        '<img id="stream" alt="Camera Stream" crossorigin="anonymous" />\n'
        '      <script>\n'
        '        window.appCompleteFrameVideo = !!(window.Android && window.ReadableStream && window.TextDecoder &&\n'
        '          window.AbortController && window.Response && "body" in window.Response.prototype);\n'
        '        if (!window.appCompleteFrameVideo) document.getElementById("stream").src = "http://192.168.4.1:81/stream?fps=12";\n'
        '      </script>',
        "APP 启动时只建立一种 MJPEG 连接",
    )
    html = patch_once(
        html,
        'stream.src = "http://192.168.4.1:81/stream";',
        'stream.src = "http://192.168.4.1:81/stream?fps=12";',
        "推流地址按模式限帧（无缓存参数）",
    )
    html = patch_once(
        html,
        'stream.src = "http://192.168.4.1:81/stream?t=" + Date.now();',
        'stream.src = "http://192.168.4.1:81/stream?fps=12&t=" + Date.now();',
        "推流地址按模式限帧（带缓存参数）",
    )

    # /cam 给出在线状态和协议能力，启动时无需再发同类请求。
    html = patch_once(
        html,
        '      updatePortraitMobileVideoLayout();\n      updateAppEsp32Status();',
        '      updatePortraitMobileVideoLayout();',
        "启动时复用 /cam 状态",
    )
    html = patch_once(
        html,
        "      setInterval(updateAppEsp32Status, 3000);\n",
        "",
        "合并在线状态检查",
    )
    html = patch_once(
        html,
        '      el.classList.remove("online", "offline");',
        '''      if (online === true && el.classList.contains("online")) return;
      if (online === false && el.classList.contains("offline")) return;
      el.classList.remove("online", "offline");''',
        "仅在设备在线状态变化时更新界面",
    )
    html = patch_once(
        html,
        '''    function listPhotos(showLog = false) {
      fetch("/sd/list?dir=/photos")''',
        '''    function isMediaDrawerOpen() {
      return Boolean(document.querySelector(".media-details-inline[open]"));
    }

    function listPhotos(showLog = false) {
      if (!showLog && !isMediaDrawerOpen()) return;
      fetch("/sd/list?dir=/photos")''',
        "refresh photos when the media drawer is visible",
    )
    html = patch_once(
        html,
        '''    function listVideos(showLog = false) {
      fetch("/sd/list?dir=/videos")''',
        '''    function listVideos(showLog = false) {
      if (!showLog && !isMediaDrawerOpen()) return;
      fetch("/sd/list?dir=/videos")''',
        "refresh videos when the media drawer is visible",
    )
    html = patch_once(
        html,
        '''          updateSDStatus();
          updateMediaFileLists();
        })
        .catch(e => log("清空"''',
        '''          updateSDStatus();
          if (isPhoto) listPhotos(false);
          else listVideos(false);
        })
        .catch(e => log("清空"''',
        "refresh the cleared media directory only",
    )
    html = patch_once(
        html,
        '''      const details = document.querySelector(".media-details-inline");
      if (!details) return;''',
        '''      const details = document.querySelector(".media-details-inline");
      if (!details) return;
      details.addEventListener("toggle", () => {
        if (details.open) updateMediaFileLists();
      });
      if (details.open) updateMediaFileLists();''',
        "refresh media on drawer open",
    )
    html = patch_once(
        html,
        '''      updateVideoStatus();
      updateMediaFileLists();

      initKeyboardControl();''',
        '''      updateVideoStatus();

      initKeyboardControl();''',
        "defer the first media scan until drawer opens",
    )

    # 追加在文件末尾：新 <style>/<script> 优先级最高，且不会打乱原有顺序
    html = html.rstrip("\n") + "\n\n" + CSS.strip() + "\n\n" + JS.strip() + "\n"
    html = html.replace("</body>", RC_DRIVE.strip() + "\n" + GEAR_SYNC_JS.strip() + "\n</script>\n</body>", 1)

    checks = {
        "btnRestartEsp32": html.count('id="btnRestartEsp32"'),
        "btnPhotoMode": html.count('id="btnPhotoMode"'),
        "photo-cell": html.count('class="photo-cell"'),
        "log-selftest-btn(0 expected)": html.count("log-selftest-btn"),
        "btnStreamFullscreen(0 expected)": html.count('id="btnStreamFullscreen"'),
        "app-web-features-js": html.count('id="app-web-features-js"'),
        "app-web-features-css": html.count('id="app-web-features-css"'),
        "rc-drive": html.count('id="rc-drive"'),
        "runSelfTest(0 expected)": html.count("runSelfTest"),
        "deleteMediaFile": html.count("deleteMediaFile"),
        "syncCameraState(0 expected)": html.count("syncCameraState"),
    }
    print("base bytes:", src_bytes, "-> out bytes:", len(html.encode("utf-8")), "lines:", html.count("\n") + 1)
    for k, v in checks.items():
        print("  %-28s %d" % (k, v))

    if write:
        outputs = (OUT_APP,) if app_only else (OUT_APP, OUT_DEVICE)
        page = html.encode("utf-8")
        for path in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(page)
            print("written:", path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate the bundled QRobot Android/WebView page.")
    parser.add_argument("--write", action="store_true", help="write the APK asset and firmware/data/app.html")
    parser.add_argument("--app-only", action="store_true", help="write only the APK asset")
    args = parser.parse_args()
    main(write=args.write, app_only=args.app_only)










