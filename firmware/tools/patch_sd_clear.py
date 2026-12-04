#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
补丁：清空照片/视频时，顺带删掉打包导出的 /export/media.zip。

问题：页面上「清空照片」「清空视频」之后，SD 已用空间仍显示 18MB 下不去——
      那个 media.zip（20,010,172 B）是「打包下载」生成的产物，/sd/clear 没有删它。
做法：
  1) photos / videos 两个分支，清完各自目录后再删 /export/media.zip；
  2) 新增 target=all：照片 + 视频 + 导出包一起清；
  3) 删除数量里把 zip 也算进去，日志写明，便于核对。
"""


EXPORT_CLEAN = """  // 清空照片/视频时顺带删掉打包导出的 media.zip：
  // 它是这两类文件的衍生物，留着会白占十几 MB，用户会以为「清空后空间没归零」。
  if (SD.exists("/export/media.zip")) {
    if (SD.remove("/export/media.zip")) {
      deleted++;
      logPrintf("[SD] removed stale /export/media.zip");
    }
  }
"""


def patch_once(text, old, new, tag):
    n = text.count(old)
    assert n == 1, "[%s] 匹配 %d 次（应为 1 次）" % (tag, n)
    return text.replace(old, new)


def apply(text):
    # 1) photos 分支
    text = patch_once(
        text,
        """  if (target == "photos") {
    deleted = deleteDirContents("/photos");
    SD.mkdir("/photos");
    resetFileIndex(true, false);      // 清空后照片编号从 1 重新开始
  } else if (target == "videos") {
    deleted = deleteDirContents("/videos");
    SD.mkdir("/videos");
    resetFileIndex(false, true);      // 清空后视频编号从 1 重新开始
  } else {""",
        """  if (target == "photos") {
    deleted = deleteDirContents("/photos");
    SD.mkdir("/photos");
    resetFileIndex(true, false);      // 清空后照片编号从 1 重新开始
""" + EXPORT_CLEAN + """  } else if (target == "videos") {
    deleted = deleteDirContents("/videos");
    SD.mkdir("/videos");
    resetFileIndex(false, true);      // 清空后视频编号从 1 重新开始
""" + EXPORT_CLEAN + """  } else if (target == "all") {
    // 一次性清空：照片 + 视频 + 导出包
    deleted += deleteDirContents("/photos");
    SD.mkdir("/photos");
    deleted += deleteDirContents("/videos");
    SD.mkdir("/videos");
    if (SD.exists("/export/media.zip")) {
      if (SD.remove("/export/media.zip")) deleted++;
    }
    resetFileIndex(true, true);
    logPrintf("[SD] cleared all media, deleted=%lu", (unsigned long)deleted);
  } else {""",
        "清空时顺带删除导出包 + 支持 target=all",
    )
    return text
