from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from cv_stream_base.core.ingest.models import AspectMode


def resolve_target_size(
    src_w: int,
    src_h: int,
    target_w: int | None,
    target_h: int | None,
    aspect_ratio: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """根据可选的目标宽高和长宽比约束，推算最终输出分辨率 (width, height)。"""
    if src_w <= 0 or src_h <= 0:
        raise ValueError("source dimensions must be > 0")
    if target_w is not None and target_w <= 0:
        raise ValueError("target_w must be > 0")
    if target_h is not None and target_h <= 0:
        raise ValueError("target_h must be > 0")

    # 1) 宽高均已显式指定时直接采用
    if target_w and target_h:
        return int(target_w), int(target_h)

    # 2) 指定了目标长宽比约束：已知单边则按比例推算另一边，均未指定则按该比例内接适配原图
    if aspect_ratio is not None:
        rw, rh = aspect_ratio
        if rw <= 0 or rh <= 0:
            raise ValueError("aspect_ratio components must be > 0")
        ratio = rw / rh
        if target_w and not target_h:
            return int(target_w), max(1, int(round(target_w / ratio)))
        if target_h and not target_w:
            return max(1, int(round(target_h * ratio))), int(target_h)
        src_ratio = src_w / src_h
        if src_ratio > ratio:
            return max(1, int(round(src_h * ratio))), src_h
        return src_w, max(1, int(round(src_w / ratio)))

    # 3) 未指定长宽比但指定了单边：按原图比例等比推算另一边
    if target_w and not target_h:
        scale = target_w / src_w
        return int(target_w), max(1, int(round(src_h * scale)))
    if target_h and not target_w:
        scale = target_h / src_h
        return max(1, int(round(src_w * scale))), int(target_h)

    return src_w, src_h


def _restore_channels(resized: np.ndarray, src_ndim: int) -> np.ndarray:
    """OpenCV resize 会压缩单通道 (H, W, 1) 为 2D，按原图维度还原尾维。"""
    if src_ndim == 3 and resized.ndim == 2:
        return resized[:, :, np.newaxis]
    return resized


def _scaled_dimensions(src_w: int, src_h: int, dst_w: int, dst_h: int) -> tuple[int, int, int]:
    """按目标包围框等比计算缩放后的 (width, height, OpenCV 插值方法)。"""
    scale = min(dst_w / src_w, dst_h / src_h)
    new_w = min(dst_w, max(1, int(round(src_w * scale))))
    new_h = min(dst_h, max(1, int(round(src_h * scale))))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    return new_w, new_h, interp


def transform_frame(
    image: np.ndarray,
    *,
    width: int | None = None,
    height: int | None = None,
    aspect_mode: AspectMode | str = AspectMode.LETTERBOX,
    aspect_ratio: tuple[int, int] | None = None,
    pad_color: tuple[int, int, int] = (0, 0, 0),
) -> np.ndarray:
    """按目标分辨率与长宽比模式（保持/拉伸/黑边填充/居中裁剪）变换 BGR 帧画面。"""
    if image.ndim < 2 or image.size == 0 or image.shape[0] <= 0 or image.shape[1] <= 0:
        raise ValueError("input image must be non-empty with positive dimensions")

    # 1) 计算最终目标尺寸；若与原图一致则零拷贝直接返回
    mode = AspectMode(aspect_mode) if not isinstance(aspect_mode, AspectMode) else aspect_mode
    src_h, src_w = image.shape[:2]
    dst_w, dst_h = resolve_target_size(src_w, src_h, width, height, aspect_ratio)

    if dst_w == src_w and dst_h == src_h:
        return image

    # 2) 按长宽比模式变换：下采样用 INTER_AREA 抑制锯齿，上采样用 INTER_LINEAR 兼顾速度与画质
    if mode == AspectMode.KEEP:
        # 等比缩放至不超过目标尺寸，不拉伸也不补黑边
        new_w, new_h, interp = _scaled_dimensions(src_w, src_h, dst_w, dst_h)
        return _restore_channels(cv2.resize(image, (new_w, new_h), interpolation=interp), image.ndim)

    if mode == AspectMode.STRETCH:
        # 强制拉伸至目标分辨率，忽略原图比例
        interp = cv2.INTER_AREA if (dst_w < src_w or dst_h < src_h) else cv2.INTER_LINEAR
        return _restore_channels(cv2.resize(image, (dst_w, dst_h), interpolation=interp), image.ndim)

    if mode == AspectMode.LETTERBOX:
        # 等比缩放后居中贴入固定尺寸画布，四周以 pad_color 补边（兼容 2D 灰度与 3/4 通道图）
        new_w, new_h, interp = _scaled_dimensions(src_w, src_h, dst_w, dst_h)
        resized = cv2.resize(image, (new_w, new_h), interpolation=interp)
        if image.ndim == 2:
            canvas = np.full((dst_h, dst_w), pad_color[0], dtype=image.dtype)
        else:
            channels = image.shape[2]
            if channels == 3:
                fill: Any = pad_color
            elif channels == 4:
                fill = (pad_color[0], pad_color[1], pad_color[2], 255)
            else:
                fill = pad_color[0]
            canvas = np.full((dst_h, dst_w, channels), fill, dtype=image.dtype)
            if resized.ndim == 2:
                resized = resized[:, :, np.newaxis]
        top = (dst_h - new_h) // 2
        left = (dst_w - new_w) // 2
        canvas[top : top + new_h, left : left + new_w] = resized
        return canvas

    # AspectMode.CENTER_CROP: 按覆盖目标区域的最小倍率等比缩放，再居中裁剪并拷贝为连续内存数组
    scale = max(dst_w / src_w, dst_h / src_h)
    new_w = max(dst_w, int(round(src_w * scale)))
    new_h = max(dst_h, int(round(src_h * scale)))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    resized = _restore_channels(cv2.resize(image, (new_w, new_h), interpolation=interp), image.ndim)
    top = (new_h - dst_h) // 2
    left = (new_w - dst_w) // 2
    return resized[top : top + dst_h, left : left + dst_w].copy()
