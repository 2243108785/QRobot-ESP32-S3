"""Watch the independent media download task for a stalled SD or socket operation."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once(
        "static uint32_t websocketProgressMs = 0;\n",
        "static uint32_t websocketProgressMs = 0;\nstatic uint32_t downloadProgressMs = 0;\n",
    )
    once(
        "  AccessPoint = 0x518D0124,\n",
        "  AccessPoint = 0x518D0124,\n  Download = 0x518D0126,\n",
    )
    once(
        '    case WatchdogReset::AccessPoint: return "watchdog-ap";\n',
        '    case WatchdogReset::AccessPoint: return "watchdog-ap";\n'
        '    case WatchdogReset::Download: return "watchdog-download";\n',
    )
    once(
        "    sendDownloadBytes(fd, reinterpret_cast<const uint8_t *>(h.c_str()), h.length());",
        "    sendDownloadBytes(fd, reinterpret_cast<const uint8_t *>(h.c_str()), h.length(),\n"
        "                      &downloadProgressMs);",
    )
    once(
        "  if (sendDownloadBytes(fd, reinterpret_cast<const uint8_t *>(header.c_str()), header.length()) &&",
        "  if (sendDownloadBytes(fd, reinterpret_cast<const uint8_t *>(header.c_str()), header.length(),\n"
        "                        &downloadProgressMs) &&",
    )
    once(
        "      if (!length || !sendDownloadBytes(fd, buffer, length)) break;",
        "      if (!length || length > want ||\n"
        "          !sendDownloadBytes(fd, buffer, length, &downloadProgressMs)) break;",
    )
    once(
        "static void downloadServerTask(void *) {\n  downloadServer.begin();",
        "static void downloadServerTask(void *) {\n  markProgress(downloadProgressMs);\n  downloadServer.begin();",
    )
    once(
        "    downloadServer.handleClient();\n    vTaskDelay(pdMS_TO_TICKS(5));",
        "    downloadServer.handleClient();\n    markProgress(downloadProgressMs);\n"
        "    vTaskDelay(pdMS_TO_TICKS(5));",
    )
    once(
        "    if (progressExpired(websocketProgressMs, now, 30000)) restartForWatchdog(WatchdogReset::WebSocket);\n",
        "    if (progressExpired(websocketProgressMs, now, 30000)) restartForWatchdog(WatchdogReset::WebSocket);\n"
        "    if (progressExpired(downloadProgressMs, now, 45000)) restartForWatchdog(WatchdogReset::Download);\n",
    )
    return text
