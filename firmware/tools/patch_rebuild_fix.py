"""切分辨率一律整颗重建：只调 set_framesize 会让帧缓冲与传感器输出不匹配，
之后 esp_camera_fb_get() 再也拿不到帧 —— 表现就是切到 VGA 后画面永久黑屏。
这是「黑屏」最根本的一条，必须覆盖掉生成器里的 fb_count 边界判断版本。"""

OLD = "  bool needRebuild = (sensor == nullptr) || ((curFs >= 12) != (fs >= 12));"
NEW = ("  bool needRebuild = (sensor == nullptr) || (curFs != fs);"
       "   // 分辨率一变就整颗重建（否则 fb 与传感器输出不匹配 → 之后抓不到帧 → 黑屏）")


def apply(text: str) -> str:
    n = text.count(OLD)
    assert n == 1, "[rebuild-fix] 补丁匹配 %d 次（应为 1 次）" % n
    return text.replace(OLD, NEW, 1)
