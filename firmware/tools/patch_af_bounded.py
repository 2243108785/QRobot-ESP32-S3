# -*- coding: utf-8 -*-
"""限制 OV5640 对焦固件上传和命令等待，避免相机长时间处于忙状态。"""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    marker = "bool OV5640_InitAutoFocus(bool verbose) {"
    helpers = """#if HAS_OV5640_AF_LIB
// esp32-camera 当前 SCCB 端口上的 16 位地址写入。相机操作锁负责互斥。
extern "C" int SCCB_Write16(uint8_t address, uint16_t reg, uint8_t data);

static bool waitOv5640Register(sensor_t *s, uint16_t reg, int expected, uint32_t limitMs) {
  const uint32_t started = millis();
  do {
    const int value = s->get_reg(s, reg, 0xff);
    if (value == expected) return true;
    if (value < 0) return false;
    delay(5);
  } while (millis() - started < limitMs);
  return false;
}

static int loadOv5640Af(sensor_t *s) {
  const uint8_t addr = s->slv_addr;
  if (SCCB_Write16(addr, 0x3000, 0x20) != 0) return -1;
  const uint32_t started = millis();
  // 固件字节覆盖整寄存器，无须先逐一读回旧值。
  for (size_t i = 0; i < sizeof(OV5640_AF_Config); ++i) {
    if (millis() - started > 5000 ||
        SCCB_Write16(addr, 0x8000 + i, OV5640_AF_Config[i]) != 0) return -1;
    if ((i & 127) == 127) delay(1);
  }
  for (uint16_t reg = OV5640_CMD_MAIN; reg <= OV5640_CMD_PARA4; ++reg) {
    if (SCCB_Write16(addr, reg, 0) != 0) return -1;
  }
  if (SCCB_Write16(addr, OV5640_CMD_FW_STATUS, FW_STATUS_S_FIRMWARE) != 0 ||
      SCCB_Write16(addr, 0x3000, 0) != 0) return -1;
  return waitOv5640Register(s, OV5640_CMD_FW_STATUS, FW_STATUS_S_IDLE, 1100) ? 0 : 1;
}

static int startOv5640ContinuousAf(sensor_t *s) {
  const uint8_t addr = s->slv_addr;
  if (SCCB_Write16(addr, OV5640_CMD_MAIN, 0x01) != 0 ||
      SCCB_Write16(addr, OV5640_CMD_MAIN, 0x08) != 0 ||
      !waitOv5640Register(s, OV5640_CMD_ACK, 0, 450) ||
      SCCB_Write16(addr, OV5640_CMD_ACK, 1) != 0 ||
      SCCB_Write16(addr, OV5640_CMD_MAIN, AF_CONTINUE_AUTO_FOCUS) != 0) return -1;
  return waitOv5640Register(s, OV5640_CMD_ACK, 0, 1500) ? 0 : 2;
}
#endif

"""
    text = replace_once(text, marker, helpers + marker)
    text = replace_once(
        text, "  ov5640.start(s);\n\n  int ret = ov5640.focusInit();",
        "  int ret = ov5640.start(s) ? loadOv5640Af(s) : -1;",
    )
    old = "ret = ov5640.autoFocusMode();"
    assert text.count(old) == 2, "[af-bounded] 自动对焦入口数量已变化"
    return text.replace(old, "ret = startOv5640ContinuousAf(s);")
