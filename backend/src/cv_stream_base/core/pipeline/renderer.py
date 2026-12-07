from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult, Detection

_FONT_CANDIDATES = (
    # macOS 常用中文字体
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    # Linux 常用中文字体
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    # Windows 常用中文字体
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
)


@lru_cache(maxsize=8)
def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | None:
    """按跨平台候选顺序加载中文字体并做 LRU 缓存，避免每帧重复打开字体文件。"""
    for font_path in _FONT_CANDIDATES:
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=size)
            except OSError:
                continue
    return None


def _needs_unicode_font(text: str) -> bool:
    return any(ord(ch) > 127 for ch in text)


class FrameRenderer:
    """
    面向 JSON 模式算法的高性能画框渲染器。

    矩形框与英文标签直接使用 OpenCV（C++ 释放 GIL），仅在包含中文字符时
    才切换至 Pillow 并复用 LRU 缓存的字体对象，避免每帧重复读盘导致掉帧。
    """

    def __init__(self, *, show_hud: bool = True, font_size: int = 18) -> None:
        self._show_hud = show_hud
        self._font_size = font_size

    def render(self, packet: FramePacket, result: AlgoResult, *, stream_name: str = "") -> np.ndarray:
        # 1) 图片模式直接拷贝算法已标注画面；JSON 模式拷贝原图后按检测结果画框
        if result.rendered_image is not None:
            canvas = result.rendered_image.copy()
        else:
            canvas = packet.image.copy()
            self._draw_detections(canvas, result.detections)

        # 2) 按配置在顶部叠加半透明 HUD 状态条（流名、帧号、推理耗时）
        if self._show_hud:
            hud = f"{stream_name or packet.stream_id} | #{packet.frame_id} | algo {result.inference_ms:.1f}ms"
            self._draw_hud_bar(canvas, hud)

        return canvas

    def _draw_detections(self, canvas: np.ndarray, detections: list[Detection]) -> None:
        if not detections:
            return

        unicode_labels: list[tuple[int, int, str, tuple[int, int, int]]] = []

        # 1) 遍历检测框：矩形框与纯 ASCII 标签直接用 OpenCV 绘制，含中文标签暂存待批量渲染
        for det in detections:
            x1, y1, x2, y2 = det.bbox
            color = det.color or ((40, 50, 235) if det.is_alert else (45, 200, 90))
            cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)

            text = f"{det.label} {det.score:.2f}"
            if _needs_unicode_font(text) and _load_cjk_font(self._font_size) is not None:
                unicode_labels.append((x1, max(4, y1 - self._font_size - 8), text, color))
            else:
                (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
                top = max(0, y1 - th - 8)
                cv2.rectangle(canvas, (x1, top), (x1 + tw + 8, top + th + 8), color, -1)
                cv2.putText(
                    canvas,
                    text,
                    (x1 + 4, top + th + 4),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (255, 255, 255),
                    1,
                    cv2.LINE_AA,
                )

        # 2) 统一转一次 Pillow 批量绘制全部中文标签，避免每个框重复做全图 BGR<->RGB 转换
        if unicode_labels:
            self._draw_unicode_labels(canvas, unicode_labels)

    def _draw_unicode_labels(
        self,
        canvas: np.ndarray,
        labels: list[tuple[int, int, str, tuple[int, int, int]]],
    ) -> None:
        font = _load_cjk_font(self._font_size)
        if font is None:
            return
        # 1) 转为 Pillow RGB 画布，批量绘制所有中文标签底框与白色文字
        pil_img = Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(pil_img)
        for x, y, text, bgr_color in labels:
            rgb_color = (bgr_color[2], bgr_color[1], bgr_color[0])
            bbox = draw.textbbox((x, y), text, font=font)
            draw.rectangle(
                (bbox[0] - 4, bbox[1] - 2, bbox[2] + 4, bbox[3] + 2),
                fill=rgb_color,
            )
            draw.text((x, y), text, font=font, fill=(255, 255, 255))
        # 2) 原地写回原 BGR 数组，保持调用方持有的 canvas 引用一致
        canvas[:] = cv2.cvtColor(np.asarray(pil_img), cv2.COLOR_RGB2BGR)

    def _draw_hud_bar(self, canvas: np.ndarray, text: str) -> None:
        # 1) 在画面顶部合成 32px 高的半透明深色底条
        h, w = canvas.shape[:2]
        overlay = canvas.copy()
        cv2.rectangle(overlay, (0, 0), (w, 32), (16, 20, 28), -1)
        cv2.addWeighted(overlay, 0.65, canvas, 0.35, 0, canvas)

        # 2) 含中文时走 Pillow 渲染，纯 ASCII 走 OpenCV 快速渲染
        if _needs_unicode_font(text) and _load_cjk_font(16) is not None:
            self._draw_unicode_labels(canvas, [(10, 6, text, (16, 20, 28))])
        else:
            cv2.putText(
                canvas,
                text,
                (10, 22),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (230, 238, 248),
                1,
                cv2.LINE_AA,
            )
