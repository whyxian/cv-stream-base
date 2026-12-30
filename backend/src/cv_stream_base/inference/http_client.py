from __future__ import annotations

import io
import json
import threading
import time
from typing import Any, Literal, cast

import cv2
import httpx
import numpy as np
from PIL import Image

from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.logging import sanitize_url
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection

_MAX_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MB
_MAX_IMAGE_DIM = 8192
_MAX_IMAGE_PIXELS = 4096 * 4096
_VALID_ALERT_LEVELS = ("INFO", "WARNING", "ERROR")
_TRUTHY_HEADER_VALUES = frozenset({"1", "true", "yes", "on"})


def _should_trip_circuit_breaker(exc: Exception) -> bool:
    """仅传输超时、5xx 或 429 触发共享熔断器；4xx 客户端参数/鉴权错误与畸形响应不连坐全站。"""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500 or exc.response.status_code == 429
    return not isinstance(exc, (json.JSONDecodeError, ValueError))


def _validate_image_dimensions(raw_body: bytes) -> None:
    """在 cv2.imdecode 全量解压前通过图像头校验分辨率上限，防止解压炸弹 OOM（Fail-Closed）。"""
    width = height = 0
    try:
        with Image.open(io.BytesIO(raw_body)) as img:
            width, height = img.size
    except Image.DecompressionBombError as exc:
        raise ValueError("Inference image exceeds decompression bomb limit") from exc
    except Exception:
        # 非 Pillow 可识别头部但仍可能是合法图像，交由下游 OpenCV 解码判断
        return
    if (
        width > 0
        and height > 0
        and (width > _MAX_IMAGE_DIM or height > _MAX_IMAGE_DIM or width * height > _MAX_IMAGE_PIXELS)
    ):
        raise ValueError(f"Inference image dimensions {width}x{height} exceed safety limit")


def _parse_alerts(raw_alerts: Any) -> list[AlgoAlert]:
    if not isinstance(raw_alerts, list):
        raise ValueError("Inference payload 'alerts' must be a list")
    alerts: list[AlgoAlert] = []
    for item in raw_alerts:
        if not isinstance(item, dict):
            raise ValueError("Each alert item must be an object")
        raw_level = str(item.get("level", "WARNING")).upper()
        if raw_level not in _VALID_ALERT_LEVELS:
            raise ValueError(f"Invalid alert level: {raw_level}")
        level: Literal["INFO", "WARNING", "ERROR"] = raw_level  # type: ignore[assignment]
        detail = item.get("detail")
        message_params = item.get("message_params")
        alerts.append(
            AlgoAlert(
                message=str(item.get("message", "")),
                level=level,
                detail=detail if isinstance(detail, dict) else {},
                message_key=str(item["message_key"]) if item.get("message_key") is not None else None,
                message_params=message_params if isinstance(message_params, dict) else {},
            )
        )
    return alerts


def _parse_image_headers(headers: httpx.Headers) -> tuple[dict[str, Any], list[AlgoAlert]]:
    """从 image 模式 HTTP 响应头提取结构化元数据与告警，供 DefectFlagRule / 跨流规则判定。"""
    extra: dict[str, Any] = {}
    if raw_extra := headers.get("x-cv-extra"):
        try:
            parsed_extra = json.loads(raw_extra)
            if isinstance(parsed_extra, dict):
                extra.update(parsed_extra)
        except (ValueError, TypeError):
            pass

    if (raw_defect := headers.get("x-cv-has-defect")) is not None:
        extra["has_defect"] = raw_defect.strip().lower() in _TRUTHY_HEADER_VALUES
    if (raw_alert := headers.get("x-cv-has-alert")) is not None:
        extra["has_alert"] = raw_alert.strip().lower() in _TRUTHY_HEADER_VALUES

    alerts: list[AlgoAlert] = []
    if raw_alerts := headers.get("x-cv-alerts"):
        try:
            alerts = _parse_alerts(json.loads(raw_alerts))
        except (ValueError, TypeError):
            alerts = []
    return extra, alerts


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

        # 连续失败熔断器状态（线程安全 + 单探针半开）
        self._cb_lock = threading.Lock()
        self._consecutive_failures = 0
        self._cb_open_until = 0.0
        self._cb_half_open_probing = False
        self._cb_threshold = max(1, int(params.get("circuit_breaker_threshold", 5)))
        self._cb_base_cooldown = max(0.5, float(params.get("circuit_breaker_cooldown_sec", 10.0)))
        self._cb_max_cooldown = max(self._cb_base_cooldown, float(params.get("circuit_breaker_max_cooldown_sec", 60.0)))

        # 复用长连接池，禁用环境代理继承以防止内网/环境变量代理劫持，并支持并发度背压
        max_connections = max(1, int(params.get("max_connections", 16)))
        max_concurrency = max(1, int(params.get("max_concurrency", max_connections)))
        self._concurrency_sem = threading.BoundedSemaphore(max_concurrency)
        self._client = httpx.Client(
            timeout=self._timeout,
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=min(max_connections, max(8, max_connections // 2)),
            ),
            trust_env=False,
        )

    def _check_circuit_breaker(self) -> None:
        with self._cb_lock:
            if self._consecutive_failures < self._cb_threshold:
                return
            if time.monotonic() < self._cb_open_until:
                raise RuntimeError(f"Inference circuit breaker open for {sanitize_url(self._endpoint)}")
            if self._cb_half_open_probing:
                raise RuntimeError(
                    f"Inference circuit breaker half-open probe in progress for {sanitize_url(self._endpoint)}"
                )
            self._cb_half_open_probing = True

    def _record_success(self) -> None:
        with self._cb_lock:
            self._consecutive_failures = 0
            self._cb_open_until = 0.0
            self._cb_half_open_probing = False

    def _release_half_open_probe(self) -> None:
        """非熔断型错误或背压拒绝时仅释放半开探针锁，不计入连续故障计数。"""
        with self._cb_lock:
            self._cb_half_open_probing = False

    def _record_failure(self) -> None:
        with self._cb_lock:
            self._consecutive_failures += 1
            self._cb_half_open_probing = False
            if self._consecutive_failures >= self._cb_threshold:
                exponent = min(max(0, self._consecutive_failures - self._cb_threshold), 20)
                cooldown = min(self._cb_max_cooldown, self._cb_base_cooldown * (2.0**exponent))
                self._cb_open_until = time.monotonic() + cooldown

    @staticmethod
    def _parse_json_response(raw_body: bytes) -> AlgoResult:
        payload = json.loads(raw_body)
        if not isinstance(payload, dict):
            raise ValueError("Inference JSON payload must be an object")
        raw_detections = payload.get("detections", [])
        if not isinstance(raw_detections, list):
            raise ValueError("Inference payload 'detections' must be a list")

        detections: list[Detection] = []
        for item in raw_detections:
            if not isinstance(item, dict):
                raise ValueError("Each detection item must be an object")
            bbox = item.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise ValueError("Detection bbox must be a 4-element sequence")
            try:
                bx1, by1, bx2, by2 = (cast(Any, v) for v in bbox)
                bbox_tuple = (int(bx1), int(by1), int(bx2), int(by2))
                score = float(item.get("score", 1.0))
            except (TypeError, ValueError) as exc:
                raise ValueError("Detection bbox/score contains non-numeric values") from exc
            raw_state = item.get("state")
            detections.append(
                Detection(
                    bbox=bbox_tuple,
                    label=str(item.get("label", "object")),
                    state=str(raw_state) if raw_state is not None and str(raw_state) else None,
                    score=score,
                    is_alert=bool(item.get("is_alert", False)),
                )
            )
        alerts = _parse_alerts(payload.get("alerts", []))
        raw_extra = payload.get("extra")
        return AlgoResult(
            detections=detections,
            alerts=alerts,
            extra=raw_extra if isinstance(raw_extra, dict) else {},
        )

    def process(self, packet: FramePacket) -> AlgoResult:
        # 0) 熔断开启时直接快速失败，避免无意义的 JPEG 编码 CPU 开销；并发背压防止推理节点排队雪崩
        self._check_circuit_breaker()
        if not self._concurrency_sem.acquire(timeout=min(self._timeout, 1.0)):
            self._release_half_open_probe()
            raise RuntimeError(f"Inference concurrency limit reached for {self._endpoint}")

        try:
            # 1) 将 BGR 帧在内存中编码为 JPEG（置于 try 内确保半开探测异常也能释放探测锁）
            ok, encoded = cv2.imencode(
                ".jpg",
                packet.image,
                [int(cv2.IMWRITE_JPEG_QUALITY), self._jpeg_quality],
            )
            if not ok:
                raise RuntimeError("Failed to encode frame to JPEG")

            # 2) 以流式 multipart/form-data 请求推理服务，边读边校验上限以防止大响应体 OOM
            with self._client.stream(
                "POST",
                self._endpoint,
                files={"image": ("frame.jpg", encoded.tobytes(), "image/jpeg")},
                data={"stream_id": packet.stream_id, "frame_id": str(packet.frame_id)},
                headers=self._headers or None,
            ) as resp:
                resp.raise_for_status()

                content_length_hdr = resp.headers.get("content-length")
                if content_length_hdr is not None:
                    try:
                        content_length = int(content_length_hdr)
                    except ValueError:
                        content_length = 0
                    if content_length > _MAX_RESPONSE_BYTES:
                        raise ValueError("Inference response exceeds 10MB limit")

                chunks: list[bytes] = []
                total_bytes = 0
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > _MAX_RESPONSE_BYTES:
                        raise ValueError("Inference response exceeds 10MB limit")
                    chunks.append(chunk)
                raw_body = b"".join(chunks)
                resp_headers = resp.headers

            # 3) 按返回模式解析结果：image 模式先校验图像头尺寸再解码，json 模式解析检测框与透传字段
            if self._response_mode == "image":
                _validate_image_dimensions(raw_body)
                arr = np.frombuffer(raw_body, dtype=np.uint8)
                decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if decoded is None:
                    raise ValueError("Inference service returned invalid image bytes")
                extra, alerts = _parse_image_headers(resp_headers)
                result = AlgoResult(rendered_image=decoded, alerts=alerts, extra=extra)
            else:
                result = self._parse_json_response(raw_body)
        except Exception as exc:
            if _should_trip_circuit_breaker(exc):
                self._record_failure()
            else:
                self._release_half_open_probe()
            raise
        finally:
            self._concurrency_sem.release()

        self._record_success()
        return result

    def close(self) -> None:
        self._client.close()
