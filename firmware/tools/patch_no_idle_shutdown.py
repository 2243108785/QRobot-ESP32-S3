# -*- coding: utf-8 -*-
"""v1.58 固件：取消摄像头自动待机（用户要求），保留手动开关与自动开机。"""


def apply(text: str) -> str:
    def once(old, new, tag):
        nonlocal text
        n = text.count(old)
        assert n == 1, "[no-idle-off] %s 匹配 %d 次（应为 1 次）" % (tag, n)
        text = text.replace(old, new, 1)

    # 1) 增加开关变量
    once(
        "volatile bool cameraRebuilding = false;",
        "volatile bool cameraRebuilding = false;\n"
        "// 摄像头空闲自动待机开关：用户要求“一直开着”，默认关闭\n"
        "volatile bool cameraIdleShutdownEnabled = false;",
        "空闲待机开关",
    )

    # 2) Camera_AutoShutdown 入口直接返回
    once(
        """void Camera_AutoShutdown()
{
  if (!cameraOn || cameraStarting) return;""",
        """void Camera_AutoShutdown()
{
  // 用户要求取消自动关机：只在手动 /camera/power 或异常时才关机。
  if (!cameraIdleShutdownEnabled) return;
  if (!cameraOn || cameraStarting) return;""",
        "自动关机开关",
    )

    return text
