"""高清拍照安全补丁：临时切换不改 NVS、PSRAM 不足时跳过、UXGA 失败自动退回 HD。"""

PAIRS = [
    (
        "volatile bool cameraWakeRequested = false;",
        "volatile bool cameraWakeRequested = false;\nvolatile bool cameraFramesizeTemporary = false;   // 高清拍照临时切换：不改持久化分辨率",
        "临时切换标志",
    ),
    (
        "    // 重建前把目标分辨率写进 NVS（持久化，供网页显示），\n"
        "    // 但真正传给 initCamera() 的是 override 变量，避免 Preferences 抢用导致写失败。\n"
        "    preferences.begin(\"camera\", false);\n"
        "    preferences.putInt(\"framesize\", fs);\n"
        "    preferences.end();",
        "    // 重建前把目标分辨率写进 NVS（持久化，供网页显示），\n"
        "    // 但真正传给 initCamera() 的是 override 变量，避免 Preferences 抢用导致写失败。\n"
        "    if (cameraFramesizeTemporary) {\n"
        "      logPrintf(\"[CAMERA] temporary switch to %d (NVS untouched)\", fs);\n"
        "    } else {\n"
        "      preferences.begin(\"camera\", false);\n"
        "      preferences.putInt(\"framesize\", fs);\n"
        "      preferences.end();\n"
        "    }",
        "临时切换不写 NVS",
    ),
    (
        "      logPrint(\"[CAMERA] reinit failed\");\n"
        "      return false;",
        "      logPrint(\"[CAMERA] reinit failed, fallback to HD (1280x720)\");\n"
        "      cameraFramesizeOverride = 11;   // 兜底：退回 HD，避免摄像头变砖\n"
        "      preferences.begin(\"camera\", false);\n"
        "      preferences.putInt(\"framesize\", 11);\n"
        "      preferences.end();\n"
        "      delay(120);\n"
        "      if (initCamera()) {\n"
        "        cameraOn = true;\n"
        "        cameraInitialized = true;\n"
        "        cameraFramesizeOverride = -1;\n"
        "        fs = 11;\n"
        "        ok = true;\n"
        "        logPrint(\"[CAMERA] fallback to HD ok\");\n"
        "      } else {\n"
        "        cameraOn = false;\n"
        "        streamStopRequested = true;\n"
        "        cameraFramesizeOverride = -1;\n"
        "        setCameraPower(false);\n"
        "        logPrint(\"[CAMERA] reinit failed (fallback also failed)\");\n"
        "        return false;\n"
        "      }",
        "重建失败退回 HD",
    ),
    (
        "            if (!applyCameraFramesizeSafe(FRAMESIZE_UXGA)) {\n"
        "              logPrint(\"[PHOTO] HQ framesize switch failed, fallback to current settings\");\n"
        "              hqShot = false;\n"
        "            } else {",
        "            size_t hqFree = ESP.getFreePsram();\n"
        "            logPrintf(\"[PHOTO] HQ switch: psram_free=%u\", (unsigned)hqFree);\n"
        "            cameraFramesizeTemporary = true;   // 高清拍照不改用户设置的持久化分辨率\n"
        "            bool hqSwitched = false;\n"
        "            if (hqFree < (size_t)(4 * 1024 * 1024)) {\n"
        "              logPrintf(\"[PHOTO] HQ skipped: psram too low (%u)\", (unsigned)hqFree);\n"
        "            } else {\n"
        "              hqSwitched = applyCameraFramesizeSafe(FRAMESIZE_UXGA);\n"
        "            }\n"
        "            cameraFramesizeTemporary = false;\n"
        "\n"
        "            if (!hqSwitched) {\n"
        "              logPrint(\"[PHOTO] HQ framesize switch failed, fallback to current settings\");\n"
        "              hqShot = false;\n"
        "            } else {",
        "PSRAM 不足时跳过高清",
    ),
    (
        "            applyCameraFramesizeSafe(savedFramesize);\n"
        "            logPrintf(\"[PHOTO] restored framesize=%d quality=%d\", savedFramesize, savedQuality);",
        "            applyCameraFramesizeSafe(savedFramesize);\n"
        "            preferences.begin(\"camera\", false);   // 保险：还原后把持久化分辨率写回原值\n"
        "            preferences.putInt(\"framesize\", savedFramesize);\n"
        "            preferences.end();\n"
        "            logPrintf(\"[PHOTO] restored framesize=%d quality=%d\", savedFramesize, savedQuality);",
        "还原后写回 NVS",
    ),
]


def apply(text):
    for old, new, tag in PAIRS:
        n = text.count(old)
        if n != 1:
            raise SystemExit("[hq-safety] 补丁 [%s] 匹配 %d 次（应为 1 次）" % (tag, n))
        text = text.replace(old, new)
        print("  [hq-safety] ok: %s" % tag)
    return text
