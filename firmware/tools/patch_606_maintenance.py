"""Remove the unused SD frame writer and correct ROM reset causes."""

from patch_stream_lifetime import replace_once


def apply(text: str) -> str:
    def once(old: str, new: str) -> None:
        nonlocal text
        text = replace_once(text, old, new)

    once("TaskHandle_t sdTaskHandle = NULL;\n", "")
    once('''QueueHandle_t cameraFrameQueue = NULL;

struct CameraFrameMsg {
  uint8_t *buffer;
  size_t length;
  String path;
};

''', "")
    once('''  if (cameraFrameQueue == NULL) {
    cameraFrameQueue = xQueueCreate(4, sizeof(CameraFrameMsg));
  }

  if (sdMutex == NULL) {
    sdMutex = xSemaphoreCreateMutex();
  }

''', "")
    start = text.index("// ====================== SD Writer Task")
    end = text.index("// ====================== Download Server", start)
    text = text[:start] + text[end:]
    once('  xTaskCreatePinnedToCore(sdWriterTask, "sdWriterTask", 8192, NULL, 0, &sdTaskHandle, 0);\n', "")
    once('#include "esp_rom_sys.h"', '#include "soc/reset_reasons.h"\n#include "esp_rom_sys.h"')
    start = text.index("    switch (romCode) {")
    end = text.index('  preferences.begin("boot", false);', start)
    text = text[:start] + '''    switch (romCode) {
      case RESET_REASON_CHIP_POWER_ON: r = ESP_RST_POWERON; break;
      case RESET_REASON_CORE_SW:
      case RESET_REASON_CPU0_SW: r = ESP_RST_SW; break;
      case RESET_REASON_CORE_DEEP_SLEEP: r = ESP_RST_DEEPSLEEP; break;
      case RESET_REASON_SYS_BROWN_OUT: r = ESP_RST_BROWNOUT; break;
      case RESET_REASON_CORE_USB_UART:
      case RESET_REASON_CORE_USB_JTAG: bootResetReasonText = "software(复位/下载)"; break;
      case RESET_REASON_CORE_MWDT0:
      case RESET_REASON_CORE_MWDT1:
      case RESET_REASON_CORE_RTC_WDT:
      case RESET_REASON_CPU0_MWDT0:
      case RESET_REASON_CPU0_MWDT1:
      case RESET_REASON_CPU0_RTC_WDT:
      case RESET_REASON_SYS_RTC_WDT:
      case RESET_REASON_SYS_SUPER_WDT: r = ESP_RST_WDT; break;
      default: bootResetReasonText = "other(rom=" + String(romCode) + ")"; break;
    }
  }
  if (r != ESP_RST_UNKNOWN) bootResetReasonText = resetReasonToText(r);

''' + text[end:]
    assert "cameraFrameQueue" not in text and "sdWriterTask" not in text
    return text
