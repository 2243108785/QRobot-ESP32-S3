"""Keep ZIP export data off the control HTTP server."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once('String zipExportPath = "/export/media.zip";', r'''const String zipExportPath = "/export/media.zip";
static uint32_t mediaRevision = 0;
static uint32_t zipRevision = 0;
static bool zipExportFailed = false;

static void markMediaChanged() {
  __atomic_add_fetch(&mediaRevision, 1U, __ATOMIC_RELEASE);
}

static bool zipBuildPending() {
  return zipExportRequest || zipExporting;
}

static bool zipArchiveAvailable() {
  return !zipBuildPending() && zipExportReady;
}

static bool zipCacheCurrent() {
  return zipArchiveAvailable() &&
         __atomic_load_n(&zipRevision, __ATOMIC_ACQUIRE) ==
         __atomic_load_n(&mediaRevision, __ATOMIC_ACQUIRE);
}''')
    for result in ("len", "fb->len"):
        once(f"  file.close();\n\n  if (sdMutex) xSemaphoreGive(sdMutex);\n\n  return written == {result};",
             f"  file.close();\n  markMediaChanged();\n\n  if (sdMutex) xSemaphoreGive(sdMutex);\n\n  return written == {result};")
    once("    // videoFile.flush();\n    videoFile.close();",
         "    // videoFile.flush();\n    videoFile.close();\n    markMediaChanged();")
    once("  bool ok = SD.remove(path);\n", """  bool ok = SD.remove(path);
  if (ok && (path.startsWith("/photos/") || path.startsWith("/videos/"))) markMediaChanged();
""")
    once('  String json = "{";\n  json += "\\"ok\\":true,";\n  json += "\\"target\\":\\"" + target',
         '  zipExportReady = false;\n  markMediaChanged();\n\n'
         '  String json = "{";\n  json += "\\"ok\\":true,";\n  json += "\\"target\\":\\"" + target')

    # Count directories and capture the snapshot revision under the same locks as the build.
    once('  MutexGuard sd(sdMutex, portMAX_DELAY);\n\n  SD.mkdir("/export");',
         r'''  MutexGuard sd(sdMutex, portMAX_DELAY);
  if (videoRecording || videoFile) return false;
  const uint32_t revision = __atomic_load_n(&mediaRevision, __ATOMIC_ACQUIRE);
  zipDoneFiles = 0;
  zipTotalFiles = countDirFiles("/photos") + countDirFiles("/videos");
  zipProgress = zipTotalFiles > 0 ? 20 : 95;

  SD.mkdir("/export");''')
    once("  zip.close();\n\n  entryCountOut = entries.size();",
         "  zip.close();\n  __atomic_store_n(&zipRevision, revision, __ATOMIC_RELEASE);\n\n"
         "  entryCountOut = entries.size();")
    once("      zipExportRequest = false;\n      zipExporting = true;",
         "      zipExporting = true;\n      zipExportRequest = false;")
    once(r'''      zipDoneFiles = 0;
      zipTotalFiles = countDirFiles("/photos") + countDirFiles("/videos");

      zipProgress = (zipTotalFiles > 0) ? 20 : 95;
      if (buildMediaZip(zipExportPath, fileCount)) {''',
         "      if (buildMediaZip(zipExportPath, fileCount)) {")
    once('        logPrint("[SD] zip export failed");',
         '        __atomic_store_n(&zipExportFailed, true, __ATOMIC_RELEASE);\n'
         '        logPrint("[SD] zip export failed");')

    once("void handleSDFile() {", r'''static String zipDownloadUrl() {
  return "http://" + WiFi.softAPIP().toString() + ":82/download/export";
}

static void redirectZipDownload() {
  if (!zipArchiveAvailable()) {
    server.send(409, "text/plain", "ZIP_NOT_READY");
    return;
  }
  server.sendHeader("Location", zipDownloadUrl());
  server.send(302, "text/plain", "");
}

void handleSDFile() {''')
    once(r'''  String path = server.arg("path");
  if (!path.startsWith("/")) path = "/" + path;

  File file = SD.open(path, FILE_READ);''', r'''  String path = server.arg("path");
  if (!path.startsWith("/")) path = "/" + path;
  if (path.equalsIgnoreCase(zipExportPath)) {
    server.sendHeader("Cache-Control", "no-store");
    redirectZipDownload();
    return;
  }

  File file = SD.open(path, FILE_READ);''')
    start = text.index("// ====================== 分块下载，避免 streamFile 长时间占用 WebServer")
    end = text.index("uint32_t deleteDirContents", start)
    text = text[:start] + r'''void handleSDExport() {
  server.sendHeader("Cache-Control", "no-store");
  if (!sdReady) {
    server.send(500, "text/plain", "SD_NOT_READY");
    return;
  }

  const bool download = server.arg("download") == "1";
  // v1.87 and earlier APPs used ?ts=... for the initial request.
  const bool startOnly = server.arg("start") == "1" || (!download && server.hasArg("ts"));
  if (download || (!startOnly && zipCacheCurrent())) {
    redirectZipDownload();
    return;
  }
  if (videoRecording || videoFile) {
    server.send(409, "text/plain", "VIDEO_RECORDING");
    return;
  }
  if (zipBuildPending()) {
    server.send(200, "application/json", "{\"ok\":true,\"status\":\"generating\",\"ready\":false}");
    return;
  }
  if (zipCacheCurrent()) {
    server.send(200, "application/json", "{\"ok\":true,\"status\":\"ready\",\"ready\":true,"
                "\"download_url\":\"" + zipDownloadUrl() + "\"}");
    return;
  }

  zipProgress = 0;
  __atomic_store_n(&zipExportFailed, false, __ATOMIC_RELEASE);
  zipExportRequest = true;
  server.send(202, "application/json", "{\"ok\":true,\"status\":\"start_generate\",\"ready\":false}");
}

static void handleSDExportStatus() {
  const bool generating = zipBuildPending();
  const bool ready = !generating && zipExportReady;
  String json = "{\"generating\":";
  json += generating ? "true" : "false";
  json += ",\"ready\":";
  json += ready ? "true" : "false";
  json += ",\"progress\":" + String(ready ? 100 : (generating ? zipProgress : 0));
  if (ready) json += ",\"download_url\":\"" + zipDownloadUrl() + "\"";
  if (!generating && !ready && __atomic_load_n(&zipExportFailed, __ATOMIC_ACQUIRE)) {
    json += ",\"error\":\"ZIP_GENERATION_FAILED\"";
  }
  json += "}";
  server.sendHeader("Cache-Control", "no-store");
  server.send(200, "application/json", json);
}

''' + text[end:]
    start = text.index('  server.on("/sd/export/status"')
    end = text.index('  server.on("/sd/clear"', start)
    text = (text[:start] + '  server.on("/sd/export/status", HTTP_GET, handleSDExportStatus);\n'
            + text[end:])

    once("void handleDownloadSDFile() {\n  HTTPMethod reqMethod", r'''void handleDownloadSDFile() {
  const bool exportRoute = downloadServer.uri() == "/download/export";
  if (exportRoute) downloadServer.sendHeader("Access-Control-Allow-Origin", "*");
  HTTPMethod reqMethod''')
    once('  if (!downloadServer.hasArg("path")) {', '  if (!exportRoute && !downloadServer.hasArg("path")) {')
    once('  String path = downloadServer.arg("path");',
         '  String path = exportRoute ? zipExportPath : downloadServer.arg("path");')
    once(r'''  if (!path.startsWith("/")) path = "/" + path;

  // 防止刚结束录像时AVI仍处于写入状态''', r'''  if (!path.startsWith("/")) path = "/" + path;
  const bool exportFile = path.equalsIgnoreCase(zipExportPath);
  if (exportFile && !zipArchiveAvailable()) {
    downloadServer.send(409, "text/plain", "ZIP_NOT_READY");
    return;
  }

  // 防止刚结束录像时AVI仍处于写入状态''')
    once("  DownloadFileGuard openedFile;", r'''  if (exportFile && !zipArchiveAvailable()) {
    downloadServer.send(409, "text/plain", "ZIP_NOT_READY");
    return;
  }
  DownloadFileGuard openedFile;''')
    once('  if (!isFile) {\n    downloadServer.send(404, "text/plain", "FILE_NOT_FOUND");',
         '  if (!isFile) {\n    if (exportFile) zipExportReady = false;\n'
         '    downloadServer.send(404, "text/plain", "FILE_NOT_FOUND");')
    once(r'''               "Accept-Ranges: bytes\r\n"
               "Connection: close\r\n\r\n";''', r'''               "Accept-Ranges: bytes\r\n";
    if (exportRoute) h += "Access-Control-Allow-Origin: *\r\n";
    h += "Connection: close\r\n\r\n";''')
    once(r'''  header += "Cache-Control: no-cache\r\n";''', r'''  if (exportRoute) header += "Access-Control-Allow-Origin: *\r\n";
  header += exportRoute ? "Cache-Control: no-store\r\n" : "Cache-Control: no-cache\r\n";''')
    once('  downloadServer.on("/download/file", HTTP_ANY, handleDownloadSDFile);',
         '  downloadServer.on("/download/file", HTTP_ANY, handleDownloadSDFile);\n'
         '  downloadServer.on("/download/export", HTTP_ANY, handleDownloadSDFile);')

    return text
