"""
外部 HTTP 算法推理服务最小参考示例（独立运行，供二次开发对照协议）。

启动方式：
    uvicorn cv_stream_base.demos.http_server_example:app --host 127.0.0.1 --port 9000

随后可在前端「推理服务」中新建：
    1) driver = http_json,  endpoint = http://127.0.0.1:9000/infer/json
    2) driver = http_image, endpoint = http://127.0.0.1:9000/infer/image

无侵入扩展 `create_app()` 参考：
    from cv_stream_base.main import create_app
    app = create_app(
        enable_demos=False,              # 关闭内置 Demo
        extra_inference_specs={...},     # 注册你的算法驱动与 DISPLAY_MAP
        extra_single_rules={...},        # 注册你的单流后处理规则
        extra_multi_rules={...},         # 注册你的跨摄像头联合规则
        extra_overlay_layers=[...],      # 注册你的自定义无状态叠加层
    )
"""

from __future__ import annotations

import json
from typing import Any

import cv2
import numpy as np
from fastapi import FastAPI, File, Response, UploadFile

app = FastAPI(title="CV Stream Base - Example HTTP Inference Server")


def _decode_frame(raw: bytes) -> np.ndarray | None:
    arr = np.frombuffer(raw, dtype=np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)


@app.post("/infer/json")
async def infer_json(image: UploadFile = File(...)) -> dict[str, Any]:
    """示例 JSON 模式推理接口：返回结构化 detections 与 extra 字段。"""
    raw = await image.read()
    img = _decode_frame(raw)
    if img is None:
        return {"detections": [], "extra": {"error": "invalid_image"}}
    h, w = img.shape[:2]
    det = {
        "bbox": [int(w * 0.35), int(h * 0.3), int(w * 0.65), int(h * 0.7)],
        "label": "person",
        "state": "normal_operation",
        "score": 0.93,
        "is_alert": False,
    }
    return {
        "detections": [det],
        "extra": {
            "has_alert": False,
            "polygons": [
                {
                    "points": [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]],
                    "label": "HTTP ROI",
                    "alert": False,
                }
            ],
        },
    }


@app.post("/infer/image")
async def infer_image(image: UploadFile = File(...)) -> Response:
    """示例图像直出模式推理接口：返回绘制后的 JPEG 与 X-CV-* 协议头。"""
    raw = await image.read()
    img = _decode_frame(raw)
    if img is None:
        return Response(status_code=400, content=b"invalid image")
    h, w = img.shape[:2]
    cv2.rectangle(img, (int(w * 0.25), int(h * 0.25)), (int(w * 0.75), int(h * 0.75)), (60, 200, 120), 2)
    cv2.putText(img, "HTTP IMAGE OK", (int(w * 0.26), int(h * 0.22)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (60, 200, 120), 2)
    ok, encoded = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    if not ok:
        return Response(status_code=500, content=b"encode failed")
    headers = {
        "X-CV-Has-Defect": "false",
        "X-CV-Has-Alert": "false",
        "X-CV-Extra": json.dumps({"source": "http_image_example"}),
    }
    return Response(content=encoded.tobytes(), media_type="image/jpeg", headers=headers)
