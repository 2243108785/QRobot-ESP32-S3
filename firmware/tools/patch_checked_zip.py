"""Build and publish a checked ZIP on the SD FAT volume."""

from patch_stream_lifetime import replace_once


ZIP_WRITER = r'''// SD.begin uses the Arduino VFS mount /sd.
static constexpr char zipDirectory[] = "/sd/export";
static constexpr char zipFinalFile[] = "/sd/export/media.zip";
static constexpr char zipStageFile[] = "/sd/export/.qrobot-media.zip.part";
static constexpr char zipPreviousFile[] = "/sd/export/.qrobot-media.zip.prev";
static constexpr uint32_t zipFileSizeLimit = 0x7FFFFFFFU;  // ESP32 stdio uses signed 32-bit offsets.

struct ZipEntryInfo {
  String name;
  uint32_t size;
  uint32_t crc;
  uint32_t offset;
};

class ZipStdioFile {
 public:
  ZipStdioFile(const char *path, const char *mode) : file_(fopen(path, mode)) {}
  ~ZipStdioFile() { if (file_) fclose(file_); }
  ZipStdioFile(const ZipStdioFile &) = delete;
  ZipStdioFile &operator=(const ZipStdioFile &) = delete;
  FILE *get() const { return file_; }
  bool closeChecked() {
    FILE *file = file_;
    file_ = nullptr;
    return fclose(file) == 0;
  }

 private:
  FILE *file_;
};

static void putZip16(uint8_t *field, uint16_t value) {
  field[0] = value;
  field[1] = value >> 8;
}

static void putZip32(uint8_t *field, uint32_t value) {
  putZip16(field, value);
  putZip16(field + 2, value >> 16);
}

static bool writeZipData(FILE *zip, const void *data, size_t length) {
  return fwrite(data, 1, length, zip) == length && !ferror(zip);
}

static void reportZipBytes(size_t length) {
  __atomic_add_fetch(&zipProcessedBytes, static_cast<uint32_t>(length), __ATOMIC_RELAXED);
  markProgress(zipProgressMs);
}

static ZipExportError scanZipFolder(const char *folder, std::vector<ZipEntryInfo> &entries,
                                  uint64_t &archiveSize) {
  const String path = String("/sd/") + folder;
  DIR *dir = opendir(path.c_str());
  if (!dir) return ZipExportError::Read;
  ZipExportError result = ZipExportError::None;
  while (true) {
    errno = 0;
    struct dirent *item = readdir(dir);
    if (!item) {
      if (errno) result = ZipExportError::Read;
      break;
    }
    if (!strcmp(item->d_name, ".") || !strcmp(item->d_name, "..")) continue;
    const String name = String(folder) + "/" + item->d_name;
    const String path = String("/sd/") + name;
    struct stat info;
    if (stat(path.c_str(), &info) != 0) {
      result = ZipExportError::Read;
      break;
    }
    if (S_ISREG(info.st_mode)) {
      archiveSize += 30ULL + 46ULL + 2ULL * name.length() + static_cast<uint64_t>(info.st_size);
      if (info.st_size < 0 || archiveSize > zipFileSizeLimit ||
          name.length() > UINT16_MAX || entries.size() == UINT16_MAX - 1U) {
        result = ZipExportError::TooLarge;
        break;
      }
      entries.push_back({name, static_cast<uint32_t>(info.st_size), 0, 0});
    }
    const uint32_t scanned = __atomic_add_fetch(&zipScannedEntries, 1U, __ATOMIC_RELAXED);
    markProgress(zipProgressMs);
    if ((scanned & 15U) == 0) vTaskDelay(1);
  }
  if (closedir(dir) != 0 && result == ZipExportError::None) result = ZipExportError::Read;
  return result;
}

static ZipExportError addFileToZip(FILE *zip, ZipEntryInfo &entry) {
  const String path = String("/sd/") + entry.name;
  ZipStdioFile input(path.c_str(), "rb");
  if (!input.get()) return ZipExportError::Read;
  const long start = ftell(zip);
  if (start < 0) return ZipExportError::Write;
  entry.offset = static_cast<uint32_t>(start);
  uint8_t header[30] = {};
  putZip32(header, 0x04034B50);
  putZip16(header + 4, 20);
  putZip16(header + 26, entry.name.length());
  if (!writeZipData(zip, header, sizeof(header)) ||
      !writeZipData(zip, entry.name.c_str(), entry.name.length())) return ZipExportError::Write;
  reportZipBytes(sizeof(header) + entry.name.length());

  // The single ZIP worker owns the reusable buffer. Yield every 32 KiB during large copies.
  static uint8_t buffer[8192];
  uint32_t crc = 0xFFFFFFFFUL;
  uint32_t remaining = entry.size;
  size_t blocks = 0;
  while (remaining > 0) {
    const size_t want = min(static_cast<size_t>(remaining), sizeof(buffer));
    if (fread(buffer, 1, want, input.get()) != want || ferror(input.get())) return ZipExportError::Read;
    crc = crc32Update(crc, buffer, want);
    if (!writeZipData(zip, buffer, want)) return ZipExportError::Write;
    reportZipBytes(want);
    remaining -= want;
    if ((++blocks & 3U) == 0) vTaskDelay(1);
  }
  // Mismatched file size or a failed read invalidates the whole staged archive.
  if (fgetc(input.get()) != EOF || !feof(input.get()) || ferror(input.get()) ||
      !input.closeChecked()) return ZipExportError::Read;

  // Android ZipInputStream requires CRC and size in the local header for STORE entries.
  entry.crc = crc ^ 0xFFFFFFFFUL;
  uint8_t crcAndSizes[12];
  putZip32(crcAndSizes, entry.crc);
  putZip32(crcAndSizes + 4, entry.size);
  putZip32(crcAndSizes + 8, entry.size);
  const long end = ftell(zip);
  if (end < 0 || fseek(zip, start + 14L, SEEK_SET) != 0 ||
      !writeZipData(zip, crcAndSizes, sizeof(crcAndSizes)) ||
      fseek(zip, end, SEEK_SET) != 0) return ZipExportError::Write;
  markProgress(zipProgressMs);
  return ZipExportError::None;
}

static bool writeZipDirectory(FILE *zip, const std::vector<ZipEntryInfo> &entries) {
  const long start = ftell(zip);
  if (start < 0) return false;
  size_t emitted = 0;
  for (const ZipEntryInfo &entry : entries) {
    uint8_t header[46] = {};
    putZip32(header, 0x02014B50);
    putZip16(header + 4, 20);
    putZip16(header + 6, 20);
    putZip32(header + 16, entry.crc);
    putZip32(header + 20, entry.size);
    putZip32(header + 24, entry.size);
    putZip16(header + 28, entry.name.length());
    putZip32(header + 42, entry.offset);
    if (!writeZipData(zip, header, sizeof(header)) ||
        !writeZipData(zip, entry.name.c_str(), entry.name.length())) return false;
    reportZipBytes(sizeof(header) + entry.name.length());
    if ((++emitted & 15U) == 0) vTaskDelay(1);
  }

  const long end = ftell(zip);
  if (end < start) return false;
  uint8_t footer[22] = {};
  putZip32(footer, 0x06054B50);
  putZip16(footer + 8, entries.size());
  putZip16(footer + 10, entries.size());
  putZip32(footer + 12, end - start);
  putZip32(footer + 16, start);
  if (!writeZipData(zip, footer, sizeof(footer))) return false;
  reportZipBytes(sizeof(footer));
  return true;
}

static bool getZipPathState(const char *path, bool &exists) {
  struct stat info;
  exists = stat(path, &info) == 0;
  return exists ? S_ISREG(info.st_mode) : errno == ENOENT;
}

static bool removeZipStageFile(const char *path) {
  return unlink(path) == 0 || errno == ENOENT;
}

static bool recoverZipStage(bool &hasFinal) {
  bool hasPrevious;
  if (!getZipPathState(zipFinalFile, hasFinal) ||
      !getZipPathState(zipPreviousFile, hasPrevious)) return false;
  if (hasPrevious) {
    // A reset between the two moves leaves the previous complete ZIP under its backup name.
    if (!hasFinal && rename(zipPreviousFile, zipFinalFile) != 0) return false;
    if (hasFinal && !removeZipStageFile(zipPreviousFile)) return false;
    hasFinal = true;
  }
  return removeZipStageFile(zipStageFile);
}

static ZipExportError writeZipStage(std::vector<ZipEntryInfo> &entries, uint32_t archiveSize) {
  ZipStdioFile zip(zipStageFile, "wb");
  if (!zip.get()) return ZipExportError::Write;
  for (ZipEntryInfo &entry : entries) {
    const ZipExportError result = addFileToZip(zip.get(), entry);
    if (result != ZipExportError::None) return result;
  }
  if (!writeZipDirectory(zip.get(), entries) || ftell(zip.get()) != archiveSize ||
      fflush(zip.get()) != 0 || fsync(fileno(zip.get())) != 0 ||
      !zip.closeChecked()) return ZipExportError::Write;
  markProgress(zipProgressMs);
  struct stat info;
  if (stat(zipStageFile, &info) != 0 || info.st_size != archiveSize) return ZipExportError::Write;
  return ZipExportError::None;
}

static ZipExportError publishZipStage(bool hasFinal) {
  if (hasFinal && rename(zipFinalFile, zipPreviousFile) != 0) return ZipExportError::Publish;
  markProgress(zipProgressMs);
  if (rename(zipStageFile, zipFinalFile) != 0) {
    if (hasFinal) rename(zipPreviousFile, zipFinalFile);
    return ZipExportError::Publish;
  }
  markProgress(zipProgressMs);
  if (hasFinal) removeZipStageFile(zipPreviousFile);  // Retried by recoverZipStage if needed.
  return ZipExportError::None;
}

static ZipExportError buildMediaZip(uint32_t &entryCountOut) {
  MutexGuard download(downloadFileMutex, pdMS_TO_TICKS(12000));
  if (!download) return ZipExportError::Busy;
  {
    // A media operation may already have started before the HTTP task queued ZIP.
    MutexGuard camera(cameraOperationMutex, pdMS_TO_TICKS(150));
    if (!camera || photoInProgress) return ZipExportError::Busy;
    if (videoRecording || videoFile || videoStartRequest) return ZipExportError::VideoRecording;
  }
  MutexGuard sd(sdMutex, pdMS_TO_TICKS(4000));
  if (!sd) return ZipExportError::Busy;

  markProgress(zipProgressMs);
  if (mkdir(zipDirectory, 0775) != 0 && errno != EEXIST) return ZipExportError::Write;
  bool hasFinal;
  if (!recoverZipStage(hasFinal)) return ZipExportError::Publish;
  const uint32_t revision = __atomic_load_n(&mediaRevision, __ATOMIC_ACQUIRE);
  std::vector<ZipEntryInfo> entries;
  uint64_t archiveSize = 22;
  ZipExportError result = scanZipFolder("photos", entries, archiveSize);
  if (result == ZipExportError::None) result = scanZipFolder("videos", entries, archiveSize);
  if (result != ZipExportError::None) return result;
  __atomic_store_n(&zipTotalBytes, static_cast<uint32_t>(archiveSize), __ATOMIC_RELAXED);
  markProgress(zipProgressMs);

  result = writeZipStage(entries, static_cast<uint32_t>(archiveSize));
  if (result == ZipExportError::None) result = publishZipStage(hasFinal);
  if (result != ZipExportError::None) {
    markProgress(zipProgressMs);
    removeZipStageFile(zipStageFile);
    return result;
  }
  __atomic_store_n(&zipRevision, revision, __ATOMIC_RELEASE);
  entryCountOut = entries.size();
  return ZipExportError::None;
}


'''


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once("#include <errno.h>\n", "#include <errno.h>\n#include <dirent.h>\n"
         "#include <sys/stat.h>\n#include <unistd.h>\n")
    once("  AccessPoint = 0x518D0124,", "  AccessPoint = 0x518D0124,\n  Zip = 0x518D0125,")
    once('    case WatchdogReset::AccessPoint: return "watchdog-ap";',
         '    case WatchdogReset::AccessPoint: return "watchdog-ap";\n'
         '    case WatchdogReset::Zip: return "watchdog-zip";')
    once("static bool zipExportFailed = false;", r'''enum class ZipExportError : uint32_t { None, Read, Write, Publish, Busy, VideoRecording, Stalled, TooLarge };
static ZipExportError zipExportError = ZipExportError::None;
static uint32_t zipProgressMs = 0;
static uint32_t zipProcessedBytes = 0;
static uint32_t zipTotalBytes = 0;
static uint32_t zipScannedEntries = 0;

static const char *zipErrorText(ZipExportError error) {
  switch (error) {
    case ZipExportError::None: return nullptr;
    case ZipExportError::Read: return "ZIP_SD_READ_FAILED";
    case ZipExportError::Write: return "ZIP_SD_WRITE_FAILED";
    case ZipExportError::Publish: return "ZIP_SD_PUBLISH_FAILED";
    case ZipExportError::Busy: return "ZIP_SD_BUSY";
    case ZipExportError::VideoRecording: return "ZIP_VIDEO_RECORDING";
    case ZipExportError::Stalled: return "ZIP_GENERATION_STALLED";
    case ZipExportError::TooLarge: return "ZIP_TOO_LARGE";
  }
  return "ZIP_GENERATION_FAILED";
}

static bool zipPrivateFile(const String &path) {
  return path.equalsIgnoreCase("/export/.qrobot-media.zip.part") ||
         path.equalsIgnoreCase("/export/.qrobot-media.zip.prev");
}''')
    once("    watchdogCause = watchdogResetText();", r'''    watchdogCause = watchdogResetText();
    if (watchdogResetMark == static_cast<uint32_t>(WatchdogReset::Zip)) {
      __atomic_store_n(&zipExportError, ZipExportError::Stalled, __ATOMIC_RELEASE);
    }''')
    start = text.index("struct ZipEntryInfo")
    end = text.index("void handleSDExport()", start)
    text = text[:start] + ZIP_WRITER + text[end:]
    once("volatile uint8_t zipProgress = 0;\nvolatile uint32_t zipTotalFiles = 0;\nvolatile uint32_t zipDoneFiles = 0;\n", "")
    once(r'''  zipProgress = 0;
  __atomic_store_n(&zipExportFailed, false, __ATOMIC_RELEASE);''', r'''  __atomic_store_n(&zipProcessedBytes, 0U, __ATOMIC_RELAXED);
  __atomic_store_n(&zipTotalBytes, 0U, __ATOMIC_RELAXED);
  __atomic_store_n(&zipScannedEntries, 0U, __ATOMIC_RELAXED);
  __atomic_store_n(&zipExportError, ZipExportError::None, __ATOMIC_RELEASE);''')
    once(r'''  json += ",\"progress\":" + String(ready ? 100 : (generating ? zipProgress : 0));
  if (ready) json += ",\"download_url\":\"" + zipDownloadUrl() + "\"";
  if (!generating && !ready && __atomic_load_n(&zipExportFailed, __ATOMIC_ACQUIRE)) {
    json += ",\"error\":\"ZIP_GENERATION_FAILED\"";
  }''', r'''  const uint32_t processed = __atomic_load_n(&zipProcessedBytes, __ATOMIC_RELAXED);
  const uint32_t total = __atomic_load_n(&zipTotalBytes, __ATOMIC_RELAXED);
  const uint32_t scanned = __atomic_load_n(&zipScannedEntries, __ATOMIC_RELAXED);
  uint32_t progress = generating ? 5U : 0U;
  if (generating && total) {
    progress = 5U + static_cast<uint32_t>((94ULL * min(processed, total)) / total);
  }
  json += ",\"progress\":" + String(ready ? 100U : progress);
  json += ",\"processed_bytes\":" + String(processed);
  json += ",\"total_bytes\":" + String(total);
  json += ",\"scanned_entries\":" + String(scanned);
  if (ready) json += ",\"download_url\":\"" + zipDownloadUrl() + "\"";
  const char *error = zipErrorText(__atomic_load_n(&zipExportError, __ATOMIC_ACQUIRE));
  if (!generating && !ready && error) json += ",\"error\":\"" + String(error) + "\"";''')
    start = text.index("void zipExportTask(")
    end = text.index("// ====================== Motor Task", start)
    text = text[:start] + r'''void zipExportTask(void *parameter) {
  while (true) {
    if (zipExportRequest && !zipExporting) {
      zipExporting = true;
      zipExportRequest = false;
      zipExportReady = false;
      logPrint("[SD] background zip export started");

      uint32_t fileCount = 0;
      const ZipExportError result = buildMediaZip(fileCount);
      __atomic_store_n(&zipProgressMs, 0U, __ATOMIC_RELEASE);
      __atomic_store_n(&zipExportError, result, __ATOMIC_RELEASE);
      if (result == ZipExportError::None) {
        zipExportReady = true;
        logPrintf("[SD] zip export finished, files=%lu", (unsigned long)fileCount);
      } else {
        logPrintf("[SD] zip export failed: %s", zipErrorText(result));
      }
      zipExporting = false;
    }
    vTaskDelay(pdMS_TO_TICKS(50));
  }
}


''' + text[end:]
    once('    if (progressExpired(websocketProgressMs, now, 30000)) restartForWatchdog(WatchdogReset::WebSocket);',
         '    if (progressExpired(websocketProgressMs, now, 30000)) restartForWatchdog(WatchdogReset::WebSocket);\n'
         '    if (progressExpired(zipProgressMs, now, 25000)) restartForWatchdog(WatchdogReset::Zip);')
    once('  if (path.equalsIgnoreCase(zipExportPath)) {', r'''  if (zipPrivateFile(path)) {
    server.send(404, "text/plain", "FILE_NOT_FOUND");
    return;
  }
  if (path.equalsIgnoreCase(zipExportPath)) {''')
    once('  const bool exportFile = path.equalsIgnoreCase(zipExportPath);', r'''  if (zipPrivateFile(path)) {
    downloadServer.send(404, "text/plain", "FILE_NOT_FOUND");
    return;
  }
  const bool exportFile = path.equalsIgnoreCase(zipExportPath);''')
    once("  zipExportReady = false;\n  markMediaChanged();", r'''  removeZipStageFile(zipStageFile);
  removeZipStageFile(zipPreviousFile);
  zipExportReady = false;
  markMediaChanged();''')
    once('void handlePhotoCapture() {\n', r'''void handlePhotoCapture() {
  if (zipBuildPending()) {
    server.send(409, "text/plain", "ZIP_SD_BUSY");
    return;
  }
''')
    once('void handleVideoStart() {\n', r'''void handleVideoStart() {
  if (zipBuildPending()) {
    server.send(409, "text/plain", "ZIP_SD_BUSY");
    return;
  }
''')
    return text
