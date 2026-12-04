# -*- coding: utf-8 -*-
"""切分辨率并发保护：流客户端没退干净就不 deinit；/frame 在重建期间直接 503。"""


def apply(text: str) -> str:
    def once(old, new, tag):
        nonlocal text
        n = text.count(old)
        assert n == 1, "[switch-guard] %s 匹配 %d 次（应为 1 次）" % (tag, n)
        text = text.replace(old, new, 1)

    # 0) 新增「正在重建相机」标志（放在 streamStopRequested 后面，位置在文件头部）
    once(
        "volatile bool streamStopRequested = false;",
        "volatile bool streamStopRequested = false;\n"
        "// 正在 deinit/init 相机：此时任何 fb 操作都会踩空，/frame 必须挡掉\n"
        "volatile bool cameraRebuilding = false;",
        "cameraRebuilding 标志",
    )

    # 1) 切分辨率：客户端没退干净就放弃
    once(
        """  streamStopRequested = true;
  closeActiveStreamConnection();
  waitForStreamClientsToExit(800);

  // 2) 应用新分辨率""",
        """  streamStopRequested = true;
  closeActiveStreamConnection();
  if (!waitForStreamClientsToExit(1500)) {
    // 还有推流任务没退出：此时 deinit 会让它踩着已释放的 fb 崩溃，宁可这次不切。
    logPrintf("[CAMERA] stream clients still alive (%d), framesize switch aborted",
              (int)activeStreamClients);
    streamStopRequested = false;
    return false;
  }

  // 2) 应用新分辨率""",
        "切换前等待客户端退出",
    )

    # 2) 重建区间打上标志
    once(
        """    cameraFramesizeOverride = fs;

    esp_camera_deinit();""",
        """    cameraFramesizeOverride = fs;

    cameraRebuilding = true;
    esp_camera_deinit();""",
        "重建开始置位",
    )

    once(
        """  // 4) 放行新的流连接
  streamStopRequested = false;""",
        """  // 4) 放行新的流连接
  cameraRebuilding = false;
  streamStopRequested = false;""",
        "重建结束清位",
    )

    # 失败分支也要清位
    once(
        """      logPrint("[CAMERA] reinit failed (fallback also failed)");
        return false;""",
        """      logPrint("[CAMERA] reinit failed (fallback also failed)");
        cameraRebuilding = false;
        return false;""",
        "兜底失败清位",
    )

    # 3) /frame：重建中/未就绪时直接 503
    once(
        """void handleFrameJpeg() {
  if (!cameraOn) {
    server.send(503, "text/plain", "Camera is off");
    return;
  }""",
        """void handleFrameJpeg() {
  if (!cameraOn) {
    server.send(503, "text/plain", "Camera is off");
    return;
  }
  if (cameraRebuilding || cameraStarting || streamStopRequested) {
    // 正在重建相机（切分辨率/开机/关机）：绝不能在 deinit 之后碰 fb，
    // 否则 esp_camera_fb_get() 会踩空指针直接重启。
    server.send(503, "text/plain", "Camera busy");
    return;
  }""",
        "/frame 忙时 503",
    )

    return text
