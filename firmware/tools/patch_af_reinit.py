# -*- coding: utf-8 -*-
"""切分辨率重建摄像头后必须重新初始化 AF。

问题现象：网页/APP 的「单次对焦 / 自动对焦」两个按钮是页面按
`/camera/focus?cmd=status` 返回的 `ready` 字段决定显示与否的；
而 `applyCameraFramesizeSafe()` 里重建前会把 `ov5640AfReady/ov5640AfTriedInit`
清零，重建成功后却没人再初始化 AF → `ready:false` → 两个按钮消失，
只有手动访问一次 `/camera/focus?cmd=init` 才会回来。

修法：重建分支（含兜底 HD 分支）结束后，若本次成功且带 AF 库，补一次
`OV5640_InitAutoFocus(false)`（verbose=false，不刷日志）。
"""


def apply(text: str) -> str:
    old = """  }

  // 3) 清空 JPEG 缓存"""
    new = """  }

  // 2b) 重建完成后必须重新初始化 AF：
  //     上面 deinit 前把 ov5640AfReady/ov5640AfTriedInit 清零了，如果不在这里补回来，
  //     /camera/focus?cmd=status 会一直返回 ready:false，网页/APP 的
  //     「单次对焦 / 自动对焦」两个按钮就会消失（页面按 ready 决定是否显示）。
  if (ok && HAS_OV5640_AF_LIB) {
    ov5640AfTriedInit = false;
    OV5640_InitAutoFocus(false);
  }

  // 3) 清空 JPEG 缓存"""
    n = text.count(old)
    assert n == 1, "[af-reinit] 补丁匹配 %d 次（应为 1 次）" % n
    return text.replace(old, new, 1)
