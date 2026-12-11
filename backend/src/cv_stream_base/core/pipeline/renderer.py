from __future__ import annotations

import math
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult

_FONT_CANDIDATES = (
    # macOS 常用中文字体
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    # Linux 常用中文字体
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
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


_UnicodeLabelItem = tuple[int, int, str, tuple[int, int, int], int, bool]


def _draw_unicode_batch(
    canvas: np.ndarray,
    labels: list[_UnicodeLabelItem],
) -> None:
    if not labels or canvas.ndim < 2:
        return
    h, w = canvas.shape[:2]
    if h <= 0 or w <= 0:
        return

    # 1) 预计算所有待绘制文本的裁剪区间并求最小并集 ROI，保证跨图层仅执行单次 PIL 转换
    resolved_items: list[
        tuple[int, int, str, tuple[int, int, int], ImageFont.FreeTypeFont, bool, tuple[int, int, int, int]]
    ] = []
    ux1, uy1, ux2, uy2 = w, h, 0, 0
    for x, y, text, bgr_color, font_size, draw_bg in labels:
        font = _load_cjk_font(font_size)
        if font is None:
            continue
        left, top, right, bottom = font.getbbox(text)
        pad_x = 4 if draw_bg else 1
        pad_y = 2 if draw_bg else 1
        rx1 = max(0, min(w, int(x + left - pad_x)))
        ry1 = max(0, min(h, int(y + top - pad_y)))
        rx2 = max(0, min(w, int(x + right + pad_x + 1)))
        ry2 = max(0, min(h, int(y + bottom + pad_y + 1)))
        if rx2 <= rx1 or ry2 <= ry1:
            continue
        resolved_items.append((x, y, text, bgr_color, font, draw_bg, (rx1, ry1, rx2, ry2)))
        ux1 = min(ux1, rx1)
        uy1 = min(uy1, ry1)
        ux2 = max(ux2, rx2)
        uy2 = max(uy2, ry2)

    if not resolved_items or ux2 <= ux1 or uy2 <= uy1:
        return

    roi = canvas[uy1:uy2, ux1:ux2]
    if canvas.ndim == 2:
        pil_roi = Image.fromarray(roi).convert("RGB")
    elif canvas.shape[2] == 4:
        pil_roi = Image.fromarray(cv2.cvtColor(roi, cv2.COLOR_BGRA2RGB))
    else:
        pil_roi = Image.fromarray(cv2.cvtColor(roi, cv2.COLOR_BGR2RGB))

    draw = ImageDraw.Draw(pil_roi)
    for x, y, text, bgr_color, font, draw_bg, _bounds in resolved_items:
        lx, ly = x - ux1, y - uy1
        if draw_bg:
            rgb_color = (bgr_color[2], bgr_color[1], bgr_color[0])
            bbox = draw.textbbox((lx, ly), text, font=font)
            draw.rectangle(
                (bbox[0] - 4, bbox[1] - 2, bbox[2] + 4, bbox[3] + 2),
                fill=rgb_color,
            )
        draw.text((lx, ly), text, font=font, fill=(255, 255, 255))

    rgb_out = np.asarray(pil_roi)
    if canvas.ndim == 2:
        canvas[uy1:uy2, ux1:ux2] = cv2.cvtColor(rgb_out, cv2.COLOR_RGB2GRAY)
    elif canvas.shape[2] == 4:
        canvas[uy1:uy2, ux1:ux2, :3] = cv2.cvtColor(rgb_out, cv2.COLOR_RGB2BGR)
    else:
        canvas[uy1:uy2, ux1:ux2] = cv2.cvtColor(rgb_out, cv2.COLOR_RGB2BGR)


class OverlayLayer(Protocol):
    """
    可组合画面叠加图层协议：
    按顺序在 BGR 画布上原地绘制图元（彻底无状态，不感知任何 Client 或翻译字典）。
    未来接入 PoseLayer（骨骼）、PolygonLayer（围栏/掩码）、ObbLayer（旋转框）只需实现此协议并追加进 FrameRenderer。
    """

    def draw(
        self,
        canvas: np.ndarray,
        packet: FramePacket,
        result: AlgoResult,
        *,
        stream_name: str = "",
    ) -> None: ...


class BBoxLayer:
    """
    矩形检测框叠加图层：
    JSON 模式下绘制 `result.detections`（使用已翻译好的 `det.display_text`、置信度与颜色）；
    图像模式下检测到 `result.rendered_image is not None` 自动跳过。
    """

    def __init__(self, *, font_size: int = 18) -> None:
        self._font_size = font_size

    def draw(
        self,
        canvas: np.ndarray,
        packet: FramePacket,
        result: AlgoResult,
        *,
        stream_name: str = "",
        unicode_sink: list[_UnicodeLabelItem] | None = None,
    ) -> None:
        if result.rendered_image is not None or not result.detections:
            return

        h, w = canvas.shape[:2]
        if h <= 0 or w <= 0:
            return
        unicode_labels: list[_UnicodeLabelItem] = []

        # 1) 遍历检测框：矩形框与纯 ASCII 标签走 OpenCV C++ 绘制，含中文标签暂存待批量 Pillow 渲染
        for det in result.detections:
            if len(det.bbox) != 4:
                continue
            bx1, by1, bx2, by2 = det.bbox
            if not all(math.isfinite(float(v)) for v in (bx1, by1, bx2, by2)):
                continue
            x1 = max(0, min(w - 1, int(round(bx1))))
            y1 = max(0, min(h - 1, int(round(by1))))
            x2 = max(0, min(w - 1, int(round(bx2))))
            y2 = max(0, min(h - 1, int(round(by2))))
            if x2 <= x1 or y2 <= y1:
                continue

            color = det.color or ((40, 50, 235) if det.is_alert else (45, 200, 90))
            cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)

            text = f"{det.display_text} {det.score:.2f}"
            if _needs_unicode_font(text) and _load_cjk_font(self._font_size) is not None:
                lx = max(0, min(w - 1, x1))
                ly = max(4, min(h - 1, y1 - self._font_size - 8))
                unicode_labels.append((lx, ly, text, color, self._font_size, True))
            else:
                (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
                top = max(0, min(h - 1, y1 - th - 8))
                tx = max(0, min(w - 1, x1))
                cv2.rectangle(canvas, (tx, top), (min(w - 1, tx + tw + 8), min(h - 1, top + th + 8)), color, -1)
                cv2.putText(
                    canvas,
                    text,
                    (min(w - 1, tx + 4), min(h - 1, top + th + 4)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (255, 255, 255),
                    1,
                    cv2.LINE_AA,
                )

        # 2) 若传入跨图层批处理队列则入队，否则独立执行单次 Pillow 绘制
        if unicode_labels:
            if unicode_sink is not None:
                unicode_sink.extend(unicode_labels)
            else:
                _draw_unicode_batch(canvas, unicode_labels)


class HudLayer:
    """顶部半透明遥测 HUD 状态条图层（流名称、帧号与推理耗时）。"""

    def __init__(self, *, font_size: int = 16) -> None:
        self._font_size = font_size

    def draw(
        self,
        canvas: np.ndarray,
        packet: FramePacket,
        result: AlgoResult,
        *,
        stream_name: str = "",
        unicode_sink: list[_UnicodeLabelItem] | None = None,
    ) -> None:
        text = f"{stream_name or packet.stream_id} | #{packet.frame_id} | algo {result.inference_ms:.1f}ms"
        # 1) 仅对顶部 bar_h 区域 ROI 执行半透明混合，并按字体大小自适应高度，兼容灰度/BGRA 画布
        h, w = canvas.shape[:2]
        if h <= 0 or w <= 0:
            return
        bar_h = min(max(24, self._font_size + 16), h)
        if bar_h > 0:
            roi = canvas[:bar_h, :]
            overlay = roi.copy()
            bg_color: int | tuple[int, ...] = (
                16 if canvas.ndim == 2 else ((16, 20, 28, 255) if canvas.shape[2] == 4 else (16, 20, 28))
            )
            cv2.rectangle(overlay, (0, 0), (w, bar_h), bg_color, -1)
            cv2.addWeighted(overlay, 0.65, roi, 0.35, 0, roi)

        # 2) 含中文时走 Pillow 渲染（支持跨图层合批），纯 ASCII 走 OpenCV 快速渲染
        if _needs_unicode_font(text) and _load_cjk_font(self._font_size) is not None:
            item: _UnicodeLabelItem = (10, 6, text, (16, 20, 28), self._font_size, False)
            if unicode_sink is not None:
                unicode_sink.append(item)
            else:
                _draw_unicode_batch(canvas, [item])
        else:
            fg_color: int | tuple[int, ...] = (
                235 if canvas.ndim == 2 else ((230, 238, 248, 255) if canvas.shape[2] == 4 else (230, 238, 248))
            )
            text_y = min(h - 4, max(14, (bar_h + self._font_size) // 2 - 2))
            cv2.putText(
                canvas,
                text,
                (10, text_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                fg_color,
                1,
                cv2.LINE_AA,
            )


class FrameRenderer:
    """
    可组合图层帧渲染器：
    默认按序执行 [BBoxLayer, HudLayer]；调用方也可通过 `layers` 参数注入自定义图层（如 Pose/围栏/OCR）。
    """

    def __init__(
        self,
        *,
        show_hud: bool = True,
        font_size: int = 18,
        layers: Sequence[OverlayLayer] | None = None,
    ) -> None:
        if layers is not None:
            self._layers: list[OverlayLayer] = list(layers)
        else:
            self._layers = [BBoxLayer(font_size=font_size)]
            if show_hud:
                self._layers.append(HudLayer(font_size=min(font_size, 16)))

    def render(self, packet: FramePacket, result: AlgoResult, *, stream_name: str = "") -> np.ndarray:
        # 1) 图片模式拷贝算法已标注画面，JSON 模式拷贝原始帧，避免原地污染共享帧缓冲
        canvas = result.rendered_image.copy() if result.rendered_image is not None else packet.image.copy()
        # 2) 依次执行各叠加图层，并收集内置图层的中文标签统一做单次 BGR<->PIL 往返绘制
        unicode_batch: list[_UnicodeLabelItem] = []
        for layer in self._layers:
            if isinstance(layer, (BBoxLayer, HudLayer)):
                layer.draw(canvas, packet, result, stream_name=stream_name, unicode_sink=unicode_batch)
            else:
                layer.draw(canvas, packet, result, stream_name=stream_name)
        if unicode_batch:
            _draw_unicode_batch(canvas, unicode_batch)
        return canvas
