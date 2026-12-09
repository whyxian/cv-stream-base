from __future__ import annotations

from typing import Any, Literal

import cv2
import httpx
import numpy as np

from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection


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
        self._response_mode = response_mode
        # 复用长连接池，避免高频抽帧推理时反复 TCP 握手带来额外延迟
        self._client = httpx.Client(
            timeout=self._timeout,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )

    def process(self, packet: FramePacket) -> AlgoResult:
        # 1) 将 BGR 帧在内存中编码为 JPEG，平衡内网带宽占用与编解码 CPU 开销
        ok, encoded = cv2.imencode(
            ".jpg",
            packet.image,
            [int(cv2.IMWRITE_JPEG_QUALITY), self._jpeg_quality],
        )
        if not ok:
            raise RuntimeError("Failed to encode frame to JPEG")

        # 2) 以 multipart/form-data 发送帧图像及流/帧标识，非 2xx 响应立即抛出交由管线兜底降级
        resp = self._client.post(
            self._endpoint,
            files={"image": ("frame.jpg", encoded.tobytes(), "image/jpeg")},
            data={"stream_id": packet.stream_id, "frame_id": str(packet.frame_id)},
        )
        resp.raise_for_status()

        # 3) 按返回模式解析结果：image 模式直接解码标注图；json 模式提取原始检测框与透传字段交由规则层判定
        if self._response_mode == "image":
            arr = np.frombuffer(resp.content, dtype=np.uint8)
            decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if decoded is None:
                raise ValueError("Inference service returned invalid image bytes")
            return AlgoResult(rendered_image=decoded)

        payload = resp.json()
        detections: list[Detection] = []
        for item in payload.get("detections", []):
            bbox = item["bbox"]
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
            alerts.append(
                AlgoAlert(
                    message=str(item.get("message", "")),
                    level=item.get("level", "WARNING"),
                    detail=item.get("detail", {}),
                    message_key=item.get("message_key"),
                    message_params=item.get("message_params") or {},
                )
            )

        return AlgoResult(detections=detections, alerts=alerts, extra=payload.get("extra", {}))

    def close(self) -> None:
        self._client.close()
