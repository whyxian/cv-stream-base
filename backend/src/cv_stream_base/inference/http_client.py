from __future__ import annotations

import threading
import time
from typing import Any, Literal

import cv2
import httpx
import numpy as np

from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection

_MAX_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MB
_VALID_ALERT_LEVELS = ("INFO", "WARNING", "ERROR")


class HttpInferenceClient:
    """
    生产级通用 HTTP 推理客户端，同时支持两种外部模型返回模式：
      - `response_mode="json"`：期望推理服务返回 JSON `{"detections": [...], "alerts": [...], "extra": {...}}`
      - `response_mode="image"`：期望推理服务直接返回已标注的 JPEG/PNG 图像二进制数据

    内部使用 httpx.Client 持久化连接池 + 高速 JPEG 编码传图，降低高频抽帧时的网络开销。
    """

    def __init__(
        self,
        params: dict[str, Any],
        *,
        response_mode: Literal["json", "image"] = "json",
    ) -> None:
        self._endpoint = str(params.get("endpoint", "http://127.0.0.1:9000/infer"))
        self._timeout = float(params.get("timeout_sec", 3.0))
        self._jpeg_quality = int(params.get("jpeg_quality", 85))
        raw_headers = params.get("headers") or {}
        self._headers: dict[str, str] = {str(k): str(v) for k, v in raw_headers.items()}
        self._response_mode = response_mode

        # 连续失败熔断器状态（线程安全）
        self._cb_lock = threading.Lock()
        self._consecutive_failures = 0
        self._cb_open_until = 0.0
        self._cb_threshold = max(1, int(params.get("circuit_breaker_threshold", 5)))
        self._cb_base_cooldown = max(0.5, float(params.get("circuit_breaker_cooldown_sec", 10.0)))
        self._cb_max_cooldown = max(self._cb_base_cooldown, float(params.get("circuit_breaker_max_cooldown_sec", 60.0)))

        # 复用长连接池，避免高频抽帧推理时反复 TCP 握手带来额外延迟
        self._client = httpx.Client(
            timeout=self._timeout,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )

    def _check_circuit_breaker(self) -> None:
        with self._cb_lock:
            if self._consecutive_failures >= self._cb_threshold and time.monotonic() < self._cb_open_until:
                raise RuntimeError(f"Inference circuit breaker open for {self._endpoint}")

    def _record_success(self) -> None:
        with self._cb_lock:
            self._consecutive_failures = 0
            self._cb_open_until = 0.0

    def _record_failure(self) -> None:
        with self._cb_lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._cb_threshold:
                exponent = self._consecutive_failures - self._cb_threshold
                cooldown = min(self._cb_max_cooldown, self._cb_base_cooldown * (2.0**exponent))
                self._cb_open_until = time.monotonic() + cooldown

    def process(self, packet: FramePacket) -> AlgoResult:
        self._check_circuit_breaker()

        # 1) 将 BGR 帧在内存中编码为 JPEG，平衡内网带宽占用与编解码 CPU 开销
        ok, encoded = cv2.imencode(
            ".jpg",
            packet.image,
            [int(cv2.IMWRITE_JPEG_QUALITY), self._jpeg_quality],
        )
        if not ok:
            raise RuntimeError("Failed to encode frame to JPEG")

        try:
            # 2) 以 multipart/form-data 发送帧图像及流/帧标识，非 2xx 响应立即抛出交由管线兜底降级
            resp = self._client.post(
                self._endpoint,
                files={"image": ("frame.jpg", encoded.tobytes(), "image/jpeg")},
                data={"stream_id": packet.stream_id, "frame_id": str(packet.frame_id)},
                headers=self._headers or None,
            )
            resp.raise_for_status()

            content_length_hdr = resp.headers.get("content-length")
            if content_length_hdr is not None:
                try:
                    if int(content_length_hdr) > _MAX_RESPONSE_BYTES:
                        raise ValueError("Inference response exceeds 10MB limit")
                except ValueError as exc:
                    if "10MB" in str(exc):
                        raise
            if len(resp.content) > _MAX_RESPONSE_BYTES:
                raise ValueError("Inference response exceeds 10MB limit")

            # 3) 按返回模式解析结果：image 模式直接解码标注图；json 模式提取原始检测框与透传字段交由规则层判定
            if self._response_mode == "image":
                arr = np.frombuffer(resp.content, dtype=np.uint8)
                decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if decoded is None:
                    raise ValueError("Inference service returned invalid image bytes")
                result = AlgoResult(rendered_image=decoded)
            else:
                payload = resp.json()
                if not isinstance(payload, dict):
                    raise ValueError("Inference JSON payload must be an object")

                detections: list[Detection] = []
                for item in payload.get("detections", []):
                    bbox = item["bbox"]
                    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                        raise ValueError("Detection bbox must be a 4-element sequence")
                    raw_state = item.get("state")
                    detections.append(
                        Detection(
                            bbox=(int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])),
                            label=str(item.get("label", "object")),
                            state=str(raw_state) if raw_state is not None and str(raw_state) else None,
                            score=float(item.get("score", 1.0)),
                            is_alert=bool(item.get("is_alert", False)),
                        )
                    )

                alerts: list[AlgoAlert] = []
                for item in payload.get("alerts", []):
                    raw_level = str(item.get("level", "WARNING")).upper()
                    if raw_level not in _VALID_ALERT_LEVELS:
                        raise ValueError(f"Invalid alert level: {raw_level}")
                    level: Literal["INFO", "WARNING", "ERROR"] = raw_level  # type: ignore[assignment]
                    alerts.append(
                        AlgoAlert(
                            message=str(item.get("message", "")),
                            level=level,
                            detail=item.get("detail", {}),
                            message_key=item.get("message_key"),
                            message_params=item.get("message_params") or {},
                        )
                    )

                result = AlgoResult(detections=detections, alerts=alerts, extra=payload.get("extra", {}))
        except Exception:
            self._record_failure()
            raise

        self._record_success()
        return result

    def close(self) -> None:
        self._client.close()
