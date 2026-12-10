from __future__ import annotations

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


_UnicodeLabelItem = tuple[int, int, str, tuple[int, int, int], int, bool]


def _draw_unicode_batch(
    canvas: np.ndarray,
    labels: list[_UnicodeLabelItem],
) -> None:
    if not labels:
        return
    # 1) 整帧仅执行一次 BGR->RGB 转换，批量绘制跨图层全部中文标签与底框
    pil_img = Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_img)
    drawn_any = False
    for x, y, text, bgr_color, font_size, draw_bg in labels:
        font = _load_cjk_font(font_size)
        if font is None:
            continue
        drawn_any = True
        if draw_bg:
            rgb_color = (bgr_color[2], bgr_color[1], bgr_color[0])
            bbox = draw.textbbox((x, y), text, font=font)
            draw.rectangle(
                (bbox[0] - 4, bbox[1] - 2, bbox[2] + 4, bbox[3] + 2),
                fill=rgb_color,
            )
        draw.text((x, y), text, font=font, fill=(255, 255, 255))
    # 2) 仅在实际绘制过标签时原地写回原 BGR 数组，保持调用方持有的 canvas 引用一致
    if drawn_any:
        canvas[:] = cv2.cvtColor(np.asarray(pil_img), cv2.COLOR_RGB2BGR)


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

        unicode_labels: list[_UnicodeLabelItem] = []

        # 1) 遍历检测框：矩形框与纯 ASCII 标签走 OpenCV C++ 绘制，含中文标签暂存待批量 Pillow 渲染
        for det in result.detections:
            x1, y1, x2, y2 = det.bbox
            color = det.color or ((40, 50, 235) if det.is_alert else (45, 200, 90))
            cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)

            text = f"{det.display_text} {det.score:.2f}"
            if _needs_unicode_font(text) and _load_cjk_font(self._font_size) is not None:
                unicode_labels.append((x1, max(4, y1 - self._font_size - 8), text, color, self._font_size, True))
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
        # 1) 仅对顶部 bar_h 区域 ROI 执行半透明混合，避免整帧拷贝带来的内存带宽开销
        h, w = canvas.shape[:2]
        bar_h = min(32, h)
        if bar_h > 0:
            roi = canvas[:bar_h, :]
            overlay = roi.copy()
            cv2.rectangle(overlay, (0, 0), (w, bar_h), (16, 20, 28), -1)
            cv2.addWeighted(overlay, 0.65, roi, 0.35, 0, roi)

        # 2) 含中文时走 Pillow 渲染（支持跨图层合批），纯 ASCII 走 OpenCV 快速渲染
        if _needs_unicode_font(text) and _load_cjk_font(self._font_size) is not None:
            item: _UnicodeLabelItem = (10, 6, text, (16, 20, 28), self._font_size, False)
            if unicode_sink is not None:
                unicode_sink.append(item)
            else:
                _draw_unicode_batch(canvas, [item])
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
