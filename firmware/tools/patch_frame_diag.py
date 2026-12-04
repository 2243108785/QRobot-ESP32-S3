# -*- coding: utf-8 -*-
"""在 /cam 提供单帧请求与成功发送计数，用于诊断 APP 黑屏。"""


def apply(text: str) -> str:
    def replace_once(old: str, new: str) -> None:
        nonlocal text
        count = text.count(old)
        assert count == 1, f"[frame-diag] {old!r} 匹配 {count} 次（应为 1 次）"
        text = text.replace(old, new, 1)

    replace_once(
        'void handleFrameJpeg() {\n',
        'static uint32_t frameRequests = 0;\n'
        'static uint32_t frameServed = 0;\n'
        'static uint32_t lastFrameMs = 0;\n\n'
        'void handleFrameJpeg() {\n'
        '  ++frameRequests;\n',
    )
    replace_once(
        '  server.sendContent_P((PGM_P)latestJpegBuffer, latestJpegSize);\n',
        '  if (server.client().write_P((PGM_P)latestJpegBuffer, latestJpegSize) == latestJpegSize) {\n'
        '    ++frameServed;\n'
        '    lastFrameMs = millis();\n'
        '  }\n',
    )
    stream_frames = '  json += "\\"stream_frames\\":" + String(streamFrameCounter) + ",";\n'
    replace_once(
        stream_frames,
        stream_frames
        + '  json += "\\"frame_requests\\":" + String(frameRequests) + ",";\n'
        + '  json += "\\"frame_served\\":" + String(frameServed) + ",";\n'
        + '  json += "\\"frame_age_ms\\":";\n'
        + '  json += frameServed ? String(millis() - lastFrameMs) : "null";\n'
        + '  json += ",";\n',
    )
    return text
