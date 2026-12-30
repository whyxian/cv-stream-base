from __future__ import annotations

import contextlib
import math
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol, cast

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
    if not labels or canvas.ndim < 2 or (canvas.ndim == 3 and canvas.shape[2] not in (1, 3, 4)):
        return
    h, w = canvas.shape[:2]
    if h <= 0 or w <= 0:
        return

    # 1) 逐标签计算紧凑 ROI 并独立执行 PIL 渲染，避免跨区域并集 ROI 放大整帧拷贝与转换开销
    measure_draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    is_bgra = canvas.ndim == 3 and canvas.shape[2] == 4
    orig_dtype = canvas.dtype

    for x, y, text, bgr_color, font_size, draw_bg in labels:
        font = _load_cjk_font(font_size)
        if font is None:
            continue
        left, top, right, bottom = measure_draw.multiline_textbbox((x, y), text, font=font)
        pad_x = 4 if draw_bg else 1
        pad_y = 2 if draw_bg else 1
        rx1 = max(0, min(w, int(math.floor(left - pad_x))))
        ry1 = max(0, min(h, int(math.floor(top - pad_y))))
        rx2 = max(0, min(w, int(math.ceil(right + pad_x + 1))))
        ry2 = max(0, min(h, int(math.ceil(bottom + pad_y + 1))))
        if rx2 <= rx1 or ry2 <= ry1:
            continue

        roi = canvas[ry1:ry2, rx1:rx2]
        roi_u8 = roi if orig_dtype == np.uint8 else np.clip(roi, 0, 255).astype(np.uint8)
        if canvas.ndim == 2:
            pil_roi = Image.fromarray(roi_u8).convert("RGB")
        elif canvas.shape[2] == 1:
            pil_roi = Image.fromarray(roi_u8[:, :, 0]).convert("RGB")
        elif is_bgra:
            pil_roi = Image.fromarray(cv2.cvtColor(roi_u8, cv2.COLOR_BGRA2RGBA), mode="RGBA")
        else:
            pil_roi = Image.fromarray(cv2.cvtColor(roi_u8, cv2.COLOR_BGR2RGB))

        draw = ImageDraw.Draw(pil_roi)
        lx, ly = x - rx1, y - ry1
        if draw_bg:
            rgb_color = (bgr_color[2], bgr_color[1], bgr_color[0])
            bbox = draw.multiline_textbbox((lx, ly), text, font=font)
            bg_fill: tuple[int, ...] = (*rgb_color, 255) if is_bgra else rgb_color
            draw.rectangle(
                (bbox[0] - 4, bbox[1] - 2, bbox[2] + 4, bbox[3] + 2),
                fill=bg_fill,
            )
        fg_fill: tuple[int, ...] = (255, 255, 255, 255) if is_bgra else (255, 255, 255)
        draw.multiline_text((lx, ly), text, font=font, fill=fg_fill)

        out_arr = np.asarray(pil_roi)
        if canvas.ndim == 2:
            converted = cv2.cvtColor(out_arr, cv2.COLOR_RGB2GRAY)
        elif canvas.shape[2] == 1:
            converted = cv2.cvtColor(out_arr, cv2.COLOR_RGB2GRAY)[:, :, np.newaxis]
        elif is_bgra:
            converted = cv2.cvtColor(out_arr, cv2.COLOR_RGBA2BGRA)
        else:
            converted = cv2.cvtColor(out_arr, cv2.COLOR_RGB2BGR)

        if orig_dtype != np.uint8:
            converted = converted.astype(orig_dtype)
        canvas[ry1:ry2, rx1:rx2] = converted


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


def _parse_bgr_color(raw: Any, *, is_alert: bool = False) -> tuple[int, int, int]:
    """解析 '#rrggbb' 十六进制或 (B, G, R) 序列颜色，缺省按告警状态返回红/绿。"""
    default = (40, 50, 235) if is_alert else (45, 200, 90)
    if isinstance(raw, str):
        cleaned = raw.strip().lstrip("#")
        if len(cleaned) == 6:
            with contextlib.suppress(ValueError):
                return int(cleaned[4:6], 16), int(cleaned[2:4], 16), int(cleaned[0:2], 16)
    elif isinstance(raw, (list, tuple)) and len(raw) == 3:
        with contextlib.suppress(TypeError, ValueError):
            b, g, r = (max(0, min(255, int(cast(Any, v)))) for v in raw)
            return b, g, r
    return default


def _resolve_polygon_pts(raw_points: Any, width: int, height: int) -> np.ndarray | None:
    """将归一化 [0..1] 或像素坐标顶点列表转换为闭合 OpenCV int32 点阵。"""
    if not isinstance(raw_points, (list, tuple)) or len(raw_points) < 3:
        return None
    coords: list[tuple[float, float]] = []
    for pt in raw_points:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            return None
        try:
            fx, fy = float(cast(Any, pt[0])), float(cast(Any, pt[1]))
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return None
        coords.append((fx, fy))
    max_coord = max(max(x, y) for x, y in coords)
    min_coord = min(min(x, y) for x, y in coords)
    is_norm = min_coord >= -0.05 and max_coord <= 1.05
    scaled = [
        (
            max(0, min(width - 1, int(round(max(0.0, min(1.0, x)) * width if is_norm else x)))),
            max(0, min(height - 1, int(round(max(0.0, min(1.0, y)) * height if is_norm else y)))),
        )
        for x, y in coords
    ]
    return np.array(scaled, dtype=np.int32)


class PolygonLayer:
    """
    通用多边形/电子围栏叠加图层：
    从 `result.extra["polygons"]` 读取 `[{points, label, color, alert, fill_alpha, thickness}]` 并绘制半透明区域与标签。
    """

    def __init__(self, *, font_size: int = 16) -> None:
        self._font_size = font_size

    def draw(
        self,
        canvas: np.ndarray,
        packet: FramePacket,
        result: AlgoResult,
        *,
        stream_name: str = "",
    ) -> None:
        raw_polys = result.extra.get("polygons")
        if not isinstance(raw_polys, list) or not raw_polys:
            return
        h, w = canvas.shape[:2]
        if h <= 0 or w <= 0:
            return
        is_gray = canvas.ndim == 2 or (canvas.ndim == 3 and canvas.shape[2] == 1)
        is_bgra = canvas.ndim == 3 and canvas.shape[2] == 4
        unicode_labels: list[_UnicodeLabelItem] = []

        for item in raw_polys:
            if not isinstance(item, dict):
                continue
            pts = _resolve_polygon_pts(item.get("points"), w, h)
            if pts is None:
                continue
            bgr = _parse_bgr_color(item.get("color"), is_alert=bool(item.get("alert", False)))
            draw_color: int | tuple[int, ...] = 255 if is_gray else ((*bgr, 255) if is_bgra else bgr)
            with contextlib.suppress(TypeError, ValueError):
                alpha = max(0.0, min(0.8, float(item.get("fill_alpha", 0.18))))
                if alpha > 0.0:
                    x_min, y_min = int(pts[:, 0].min()), int(pts[:, 1].min())
                    x_max, y_max = int(pts[:, 0].max()) + 1, int(pts[:, 1].max()) + 1
                    if x_max > x_min and y_max > y_min:
                        roi = canvas[y_min:y_max, x_min:x_max]
                        overlay = roi.copy()
                        cv2.fillPoly(overlay, [pts - np.array([x_min, y_min], dtype=np.int32)], draw_color)
                        cv2.addWeighted(overlay, alpha, roi, 1.0 - alpha, 0, roi)
            with contextlib.suppress(TypeError, ValueError):
                thickness = max(1, min(12, int(item.get("thickness", 2))))
                cv2.polylines(canvas, [pts], isClosed=True, color=draw_color, thickness=thickness, lineType=cv2.LINE_AA)
            label = str(item.get("label", "")).strip()
            if label:
                lx = max(0, min(w - 1, int(pts[0, 0])))
                ly = max(24, min(h - 4, int(pts[0, 1]) - 6))
                if _needs_unicode_font(label) and _load_cjk_font(self._font_size) is not None:
                    unicode_labels.append((lx, ly, label, bgr, self._font_size, True))
                else:
                    cv2.putText(canvas, label, (lx, ly), cv2.FONT_HERSHEY_SIMPLEX, 0.55, draw_color, 1, cv2.LINE_AA)

        if unicode_labels:
            _draw_unicode_batch(canvas, unicode_labels)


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
        is_gray = canvas.ndim == 2 or (canvas.ndim == 3 and canvas.shape[2] == 1)
        unicode_labels: list[_UnicodeLabelItem] = []

        # 1) 遍历检测框：矩形框与纯 ASCII 标签走 OpenCV C++ 绘制，含中文标签暂存待本层 Pillow 渲染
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

            bgr_color = det.color or ((40, 50, 235) if det.is_alert else (45, 200, 90))
            draw_color: int | tuple[int, ...] = (
                255 if is_gray else ((*bgr_color, 255) if canvas.ndim == 3 and canvas.shape[2] == 4 else bgr_color)
            )
            cv2.rectangle(canvas, (x1, y1), (x2, y2), draw_color, 2)

            text = f"{det.display_text} {det.score:.2f}"
            if _needs_unicode_font(text) and _load_cjk_font(self._font_size) is not None:
                lx = max(0, min(w - 1, x1))
                label_h = self._font_size + 8
                candidate_ly = y1 - label_h
                # 若框顶贴近顶部 HUD 栏且框体足够高，将标签内移到框内顶部防遮挡
                if candidate_ly < 32 and (y2 - y1) > label_h + 4:
                    candidate_ly = y1 + 4
                ly = max(0, min(h - 1, candidate_ly))
                unicode_labels.append((lx, ly, text, bgr_color, self._font_size, True))
            else:
                (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
                candidate_top = y1 - th - 8
                if candidate_top < 32 and (y2 - y1) > th + 12:
                    candidate_top = y1 + 4
                top = max(0, min(h - 1, candidate_top))
                tx = max(0, min(w - 1, x1))
                fg_color: int | tuple[int, ...] = (
                    255
                    if is_gray
                    else ((255, 255, 255, 255) if canvas.ndim == 3 and canvas.shape[2] == 4 else (255, 255, 255))
                )
                cv2.rectangle(
                    canvas,
                    (tx, top),
                    (min(w - 1, tx + tw + 8), min(h - 1, top + th + 8)),
                    draw_color,
                    -1,
                )
                cv2.putText(
                    canvas,
                    text,
                    (min(w - 1, tx + 4), min(h - 1, top + th + 4)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    fg_color,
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
        is_gray = canvas.ndim == 2 or (canvas.ndim == 3 and canvas.shape[2] == 1)
        bar_h = min(max(24, self._font_size + 16), h)
        if bar_h > 0:
            roi = canvas[:bar_h, :]
            overlay = roi.copy()
            bg_color: int | tuple[int, ...] = (
                16 if is_gray else ((16, 20, 28, 255) if canvas.shape[2] == 4 else (16, 20, 28))
            )
            cv2.rectangle(overlay, (0, 0), (w, bar_h), bg_color, -1)
            cv2.addWeighted(overlay, 0.65, roi, 0.35, 0, roi)

        # 2) 含中文时走 Pillow 渲染（在本层阶段立即绘制），纯 ASCII 走 OpenCV 快速渲染
        if _needs_unicode_font(text) and _load_cjk_font(self._font_size) is not None:
            item: _UnicodeLabelItem = (10, 6, text, (16, 20, 28), self._font_size, False)
            if unicode_sink is not None:
                unicode_sink.append(item)
            else:
                _draw_unicode_batch(canvas, [item])
        else:
            fg_color: int | tuple[int, ...] = (
                235 if is_gray else ((230, 238, 248, 255) if canvas.shape[2] == 4 else (230, 238, 248))
            )
            text_y = max(0, min(h - 1, (bar_h + self._font_size) // 2 - 2))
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
    默认按序执行 [PolygonLayer, BBoxLayer, *extra_layers, HudLayer]；
    调用方也可通过 `layers` 完全自定义或 `extra_layers` 追加自定义图层（如 Pose/OCR）。
    """

    def __init__(
        self,
        *,
        show_hud: bool = True,
        font_size: int = 18,
        layers: Sequence[OverlayLayer] | None = None,
        extra_layers: Sequence[OverlayLayer] | None = None,
    ) -> None:
        if layers is not None:
            self._layers: list[OverlayLayer] = list(layers)
        else:
            self._layers = [
                PolygonLayer(font_size=min(font_size, 16)),
                BBoxLayer(font_size=font_size),
                *(extra_layers or ()),
            ]
            if show_hud:
                self._layers.append(HudLayer(font_size=min(font_size, 16)))

    def render(self, packet: FramePacket, result: AlgoResult, *, stream_name: str = "") -> np.ndarray:
        # 1) 图片模式拷贝算法已标注画面，JSON 模式拷贝原始帧，避免原地污染共享帧缓冲，并归一化 uint8
        canvas = result.rendered_image.copy() if result.rendered_image is not None else packet.image.copy()
        if canvas.dtype != np.uint8:
            canvas = np.clip(canvas, 0, 255).astype(np.uint8)
        # 2) 严格按图层顺序依次绘制（每层就地完成各自文字渲染，保证 z-order 不被跨层打乱）
        for layer in self._layers:
            layer.draw(canvas, packet, result, stream_name=stream_name)
        return canvas
