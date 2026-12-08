from __future__ import annotations

from pydantic import BaseModel, Field

from cv_stream_base.inference.base import InferenceClient, InferenceFactory, InferenceSpec
from cv_stream_base.inference.http_client import HttpInferenceClient
from cv_stream_base.inference.mock_client import MockImageDetector, MockJsonDetector
from cv_stream_base.inference.registry import InferenceServiceRegistry, ManagedInferenceProxy


class MockJsonParams(BaseModel):
    """示例 JSON 检测框推理客户端参数。"""

    alert_every_frames: int = Field(
        default=60,
        ge=1,
        le=3600,
        json_schema_extra={
            "title_key": "api.inference.mock_json_alert_title",
            "description_key": "api.inference.mock_json_alert_desc",
        },
    )
    alert_burst_frames: int = Field(
        default=5,
        ge=1,
        le=300,
        json_schema_extra={
            "title_key": "api.inference.mock_json_burst_title",
            "description_key": "api.inference.mock_json_burst_desc",
        },
    )


class MockImageParams(BaseModel):
    """示例返回图像模式推理客户端参数。"""

    defect_interval_frames: int = Field(
        default=45,
        ge=1,
        le=3600,
        json_schema_extra={
            "title_key": "api.inference.mock_image_defect_title",
            "description_key": "api.inference.mock_image_defect_desc",
        },
    )


class HttpInferenceParams(BaseModel):
    """通用 HTTP 推理客户端参数。"""

    endpoint: str = Field(
        default="http://127.0.0.1:9000/infer",
        json_schema_extra={
            "title_key": "api.inference.http_url_title",
            "description_key": "api.inference.http_url_desc",
        },
    )
    timeout_sec: float = Field(
        default=3.0,
        ge=0.2,
        le=60.0,
        json_schema_extra={
            "title_key": "api.inference.http_timeout_title",
            "description_key": "api.inference.http_timeout_desc",
        },
    )
    jpeg_quality: int = Field(
        default=85,
        ge=50,
        le=100,
        json_schema_extra={
            "title_key": "api.inference.http_jpeg_title",
            "description_key": "api.inference.http_jpeg_desc",
        },
    )


# 内置推理客户端注册表：仅负责单帧推理调用，供 /api/streams/meta 下发给前端动态表单
BUILTIN_INFERENCE_SPECS: dict[str, InferenceSpec] = {
    "mock_json": InferenceSpec(
        name="mock_json",
        label_key="api.inference.mock_json_label",
        description_key="api.inference.mock_json_desc",
        params_model=MockJsonParams,
        factory=lambda params: MockJsonDetector(params),
        output_mode="json",
    ),
    "mock_image": InferenceSpec(
        name="mock_image",
        label_key="api.inference.mock_image_label",
        description_key="api.inference.mock_image_desc",
        params_model=MockImageParams,
        factory=lambda params: MockImageDetector(params),
        output_mode="image",
    ),
    "http_json": InferenceSpec(
        name="http_json",
        label_key="api.inference.http_json_label",
        description_key="api.inference.http_json_desc",
        params_model=HttpInferenceParams,
        factory=lambda params: HttpInferenceClient(params, response_mode="json"),
        output_mode="json",
    ),
    "http_image": InferenceSpec(
        name="http_image",
        label_key="api.inference.http_image_label",
        description_key="api.inference.http_image_desc",
        params_model=HttpInferenceParams,
        factory=lambda params: HttpInferenceClient(params, response_mode="image"),
        output_mode="image",
    ),
}

BUILTIN_INFERENCE_CLIENTS: dict[str, InferenceFactory] = {
    name: spec.factory for name, spec in BUILTIN_INFERENCE_SPECS.items()
}

__all__ = [
    "BUILTIN_INFERENCE_CLIENTS",
    "BUILTIN_INFERENCE_SPECS",
    "HttpInferenceClient",
    "HttpInferenceParams",
    "InferenceClient",
    "InferenceFactory",
    "InferenceServiceRegistry",
    "InferenceSpec",
    "ManagedInferenceProxy",
    "MockImageDetector",
    "MockImageParams",
    "MockJsonDetector",
    "MockJsonParams",
]
