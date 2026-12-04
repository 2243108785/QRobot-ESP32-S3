"""ZIP 导出：给 CRC 扫描循环加让步，修 task_wdt（IDLE0 饿死）重启。

根因：getFileCRCAndSize() 整文件读取算 CRC，中间零 vTaskDelay，
3.4MB 视频要 10+ 秒连续占 CPU，zipTask 又在 core0 优先级 0 →
IDLE0 得不到调度 → 5 秒 task-wdt 直接 abort() 重启。
"""

OLD = """  uint8_t buf[512];
  uint32_t crc = 0xFFFFFFFFUL;
  uint32_t size = 0;

  while (file.available()) {
    size_t n = file.read(buf, sizeof(buf));
    crc = crc32Update(crc, buf, n);
    size += n;
  }
"""

NEW = """  uint8_t buf[512];
  uint32_t crc = 0xFFFFFFFFUL;
  uint32_t size = 0;
  uint32_t loopCount = 0;

  while (file.available()) {
    size_t n = file.read(buf, sizeof(buf));
    crc = crc32Update(crc, buf, n);
    size += n;

    // 每 32 块（16KB）让出一次 CPU：整文件算 CRC 期间不能让 IDLE0 饿死，
    // 否则 task_wdt（5 秒）会直接 abort 重启。
    if ((++loopCount & 0x1F) == 0) {
      vTaskDelay(1);
    }
  }
"""

TAG = "ZIP CRC 扫描让步"


def apply(text):
    n = text.count(OLD)
    assert n == 1, "[zip-wdt] 补丁 [%s] 匹配 %d 次（应为 1 次）" % (TAG, n)
    return text.replace(OLD, NEW)
