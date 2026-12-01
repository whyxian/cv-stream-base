from __future__ import annotations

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
    if target_w and target_h:
        return int(target_w), int(target_h)

    if aspect_ratio is not None:
        rw, rh = aspect_ratio
        ratio = rw / rh
        if target_w and not target_h:
            return int(target_w), max(2, int(round(target_w / ratio)))
        if target_h and not target_w:
            return max(2, int(round(target_h * ratio))), int(target_h)
        # 宽高均未指定时，按指定长宽比内接适配原图尺寸
        src_ratio = src_w / max(1, src_h)
        if src_ratio > ratio:
            return max(2, int(round(src_h * ratio))), src_h
        return src_w, max(2, int(round(src_w / ratio)))

    if target_w and not target_h:
        scale = target_w / max(1, src_w)
        return int(target_w), max(2, int(round(src_h * scale)))
    if target_h and not target_w:
        scale = target_h / max(1, src_h)
        return max(2, int(round(src_w * scale))), int(target_h)

    return src_w, src_h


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
    mode = AspectMode(aspect_mode) if not isinstance(aspect_mode, AspectMode) else aspect_mode
    src_h, src_w = image.shape[:2]
    dst_w, dst_h = resolve_target_size(src_w, src_h, width, height, aspect_ratio)

    if dst_w == src_w and dst_h == src_h:
        return image

    if mode == AspectMode.KEEP:
        # 等比缩放至不超过目标尺寸，不拉伸也不补黑边
        scale = min(dst_w / src_w, dst_h / src_h)
        new_w = max(2, int(round(src_w * scale)))
        new_h = max(2, int(round(src_h * scale)))
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        return cv2.resize(image, (new_w, new_h), interpolation=interp)

    if mode == AspectMode.STRETCH:
        interp = cv2.INTER_AREA if (dst_w < src_w or dst_h < src_h) else cv2.INTER_LINEAR
        return cv2.resize(image, (dst_w, dst_h), interpolation=interp)

    if mode == AspectMode.LETTERBOX:
        scale = min(dst_w / src_w, dst_h / src_h)
        new_w = max(1, int(round(src_w * scale)))
        new_h = max(1, int(round(src_h * scale)))
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        resized = cv2.resize(image, (new_w, new_h), interpolation=interp)
        canvas = np.full((dst_h, dst_w, 3), pad_color, dtype=image.dtype)
        top = (dst_h - new_h) // 2
        left = (dst_w - new_w) // 2
        canvas[top : top + new_h, left : left + new_w] = resized
        return canvas

    if mode == AspectMode.CENTER_CROP:
        scale = max(dst_w / src_w, dst_h / src_h)
        new_w = max(dst_w, int(round(src_w * scale)))
        new_h = max(dst_h, int(round(src_h * scale)))
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        resized = cv2.resize(image, (new_w, new_h), interpolation=interp)
        top = (new_h - dst_h) // 2
        left = (new_w - dst_w) // 2
        return resized[top : top + dst_h, left : left + dst_w].copy()

    return image
