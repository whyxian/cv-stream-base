from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, Field

from cv_stream_base.adapters.http_algo import HttpAlgorithmAdapter
from cv_stream_base.adapters.mock_image_algo import MockImageAlgorithmAdapter
from cv_stream_base.adapters.mock_json_algo import MockJsonAlgorithmAdapter
from cv_stream_base.core.pipeline import AdapterFactory


class MockJsonParams(BaseModel):
    """示例 JSON 模式算法参数。"""

    alert_every_frames: int = Field(
        default=60,
        ge=1,
        le=3600,
        title="模拟告警间隔（帧）",
        description="每隔多少帧触发一次模拟异常动作告警",
    )


class MockImageParams(BaseModel):
    """示例图片模式算法参数。"""

    defect_interval_frames: int = Field(
        default=45,
        ge=1,
        le=3600,
        title="模拟缺陷间隔（帧）",
        description="每隔多少帧在画面中模拟标注一次表面缺陷",
    )


class HttpAlgoParams(BaseModel):
    """通用 HTTP 算法服务调用参数。"""

    endpoint: str = Field(
        default="http://127.0.0.1:9000/infer",
        title="算法接口地址",
        description="接收帧图像的 HTTP POST 接口 URL",
    )
    timeout_sec: float = Field(
        default=3.0,
        ge=0.2,
        le=60.0,
        title="接口超时时间（秒）",
        description="单次推理请求的最大等待时间",
    )
    jpeg_quality: int = Field(
        default=85,
        ge=50,
        le=100,
        title="JPEG 压缩质量",
        description="发送给算法端的 JPEG 编码质量（50-100，推荐 85）",
    )


@dataclass(frozen=True)
class AdapterSpec:
    """算法适配器元信息：用于前端自动生成动态参数配置表单与保存前强校验。"""

    name: str
    label: str
    description: str
    params_model: type[BaseModel]
    factory: AdapterFactory


# 内置适配器元数据注册表：将 Pydantic 参数 Schema 与工厂函数绑定，供 /api/streams/meta 下发给前端动态表单
BUILTIN_ADAPTER_SPECS: dict[str, AdapterSpec] = {
    "mock_json": AdapterSpec(
        name="mock_json",
        label="示例：JSON 检测框模式",
        description="模拟 YOLO 返回检测框 JSON，由脚手架自动绘制中文标签与框体",
        params_model=MockJsonParams,
        factory=lambda params: MockJsonAlgorithmAdapter(params),
    ),
    "mock_image": AdapterSpec(
        name="mock_image",
        label="示例：算法返回图像模式",
        description="模拟缺陷检测服务直接返回已标注的处理后画面",
        params_model=MockImageParams,
        factory=lambda params: MockImageAlgorithmAdapter(params),
    ),
    "http_json": AdapterSpec(
        name="http_json",
        label="HTTP 算法接口（JSON 检测框模式）",
        description="通过 HTTP POST 发送 JPEG 帧，解析算法返回的 detections / alerts JSON",
        params_model=HttpAlgoParams,
        factory=lambda params: HttpAlgorithmAdapter(params, response_mode="json"),
    ),
    "http_image": AdapterSpec(
        name="http_image",
        label="HTTP 算法接口（返回图像模式）",
        description="通过 HTTP POST 发送 JPEG 帧，直接接收算法返回的处理后图片字节流",
        params_model=HttpAlgoParams,
        factory=lambda params: HttpAlgorithmAdapter(params, response_mode="image"),
    ),
}

# 精简工厂映射表：供 PipelineManager 按名称实例化对应算法适配器
BUILTIN_ADAPTERS: dict[str, AdapterFactory] = {
    name: spec.factory for name, spec in BUILTIN_ADAPTER_SPECS.items()
}

__all__ = [
    "AdapterSpec",
    "BUILTIN_ADAPTERS",
    "BUILTIN_ADAPTER_SPECS",
    "HttpAlgoParams",
    "HttpAlgorithmAdapter",
    "MockImageAlgorithmAdapter",
    "MockImageParams",
    "MockJsonAlgorithmAdapter",
    "MockJsonParams",
]
