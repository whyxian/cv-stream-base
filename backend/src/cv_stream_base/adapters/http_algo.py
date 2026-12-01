from __future__ import annotations

from typing import Any, Literal

import cv2
import httpx
import numpy as np

from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline import AlgoAlert, AlgoResult, Detection


class HttpAlgorithmAdapter:
    """
    生产级通用 HTTP 算法适配器模板，同时支持两种返回模式：
      - `response_mode="json"`：期望算法返回 JSON `{"detections": [...], "alerts": [...]}`
      - `response_mode="image"`：期望算法响应体直接返回 JPEG/PNG 图像二进制数据

    内部使用 httpx.Client 持久化连接池 + 高速 JPEG 编码传图，大幅降低网络传输延迟。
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
        self._client = httpx.Client(
            timeout=self._timeout,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )

    def process(self, packet: FramePacket) -> AlgoResult:
        ok, encoded = cv2.imencode(
            ".jpg",
            packet.image,
            [int(cv2.IMWRITE_JPEG_QUALITY), self._jpeg_quality],
        )
        if not ok:
            raise RuntimeError("Failed to encode frame to JPEG")

        resp = self._client.post(
            self._endpoint,
            files={"image": ("frame.jpg", encoded.tobytes(), "image/jpeg")},
            data={"stream_id": packet.stream_id, "frame_id": str(packet.frame_id)},
        )
        resp.raise_for_status()

        if self._response_mode == "image":
            arr = np.frombuffer(resp.content, dtype=np.uint8)
            decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if decoded is None:
                raise ValueError("Algorithm returned invalid image bytes")
            return AlgoResult(rendered_image=decoded)

        payload = resp.json()
        detections: list[Detection] = []
        for item in payload.get("detections", []):
            bbox = item["bbox"]
            detections.append(
                Detection(
                    bbox=(int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])),
                    label=str(item.get("label", "object")),
                    score=float(item.get("score", 1.0)),
                    is_alert=bool(item.get("is_alert", False)),
                )
            )

        alerts: list[AlgoAlert] = []
        for item in payload.get("alerts", []):
            alerts.append(
                AlgoAlert(
                    message=str(item["message"]),
                    level=item.get("level", "WARNING"),
                    detail=item.get("detail", {}),
                )
            )

        return AlgoResult(detections=detections, alerts=alerts, extra=payload.get("extra", {}))

    def close(self) -> None:
        self._client.close()
