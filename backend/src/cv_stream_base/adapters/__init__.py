from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from cv_stream_base.adapters.http_algo import HttpAlgorithmAdapter
from cv_stream_base.adapters.mock_image_algo import MockImageAlgorithmAdapter
from cv_stream_base.adapters.mock_json_algo import MockJsonAlgorithmAdapter
from cv_stream_base.core.i18n import t
from cv_stream_base.core.pipeline import AdapterFactory


class MockJsonParams(BaseModel):
    """示例 JSON 模式算法参数。"""

    alert_every_frames: int = Field(
        default=60,
        ge=1,
        le=3600,
        json_schema_extra={
            "title_key": "api.adapter.mock_json_alert_title",
            "description_key": "api.adapter.mock_json_alert_desc",
        },
    )


class MockImageParams(BaseModel):
    """示例图片模式算法参数。"""

    defect_interval_frames: int = Field(
        default=45,
        ge=1,
        le=3600,
        json_schema_extra={
            "title_key": "api.adapter.mock_image_defect_title",
            "description_key": "api.adapter.mock_image_defect_desc",
        },
    )


class HttpAlgoParams(BaseModel):
    """通用 HTTP 算法服务调用参数。"""

    endpoint: str = Field(
        default="http://127.0.0.1:9000/infer",
        json_schema_extra={
            "title_key": "api.adapter.http_url_title",
            "description_key": "api.adapter.http_url_desc",
        },
    )
    timeout_sec: float = Field(
        default=3.0,
        ge=0.2,
        le=60.0,
        json_schema_extra={
            "title_key": "api.adapter.http_timeout_title",
            "description_key": "api.adapter.http_timeout_desc",
        },
    )
    jpeg_quality: int = Field(
        default=85,
        ge=50,
        le=100,
        json_schema_extra={
            "title_key": "api.adapter.http_jpeg_title",
            "description_key": "api.adapter.http_jpeg_desc",
        },
    )


@dataclass(frozen=True)
class AdapterSpec:
    """算法适配器元信息：用于前端自动生成动态参数配置表单与保存前强校验。"""

    name: str
    label_key: str
    description_key: str
    params_model: type[BaseModel]
    factory: AdapterFactory

    @property
    def label(self) -> str:
        return t(self.label_key)

    @property
    def description(self) -> str:
        return t(self.description_key)

    def localize_meta(self, locale: str | None = None) -> dict[str, Any]:
        """按请求语言生成前端动态表单所需的元数据与本地化 JSON Schema。"""
        schema = self.params_model.model_json_schema()
        props = schema.get("properties")
        if isinstance(props, dict):
            for prop in props.values():
                if not isinstance(prop, dict):
                    continue
                # 将 json_schema_extra 中的词条键替换为当前语言的 title / description，并清理内部键
                title_key = prop.pop("title_key", None)
                desc_key = prop.pop("description_key", None)
                if isinstance(title_key, str):
                    prop["title"] = t(title_key, locale=locale)
                if isinstance(desc_key, str):
                    prop["description"] = t(desc_key, locale=locale)
        return {
            "name": self.name,
            "label": t(self.label_key, locale=locale),
            "description": t(self.description_key, locale=locale),
            "params_schema": schema,
        }


# 内置适配器元数据注册表：将 Pydantic 参数 Schema 与工厂函数绑定，供 /api/streams/meta 下发给前端动态表单
BUILTIN_ADAPTER_SPECS: dict[str, AdapterSpec] = {
    "mock_json": AdapterSpec(
        name="mock_json",
        label_key="api.adapter.mock_json_label",
        description_key="api.adapter.mock_json_desc",
        params_model=MockJsonParams,
        factory=lambda params: MockJsonAlgorithmAdapter(params),
    ),
    "mock_image": AdapterSpec(
        name="mock_image",
        label_key="api.adapter.mock_image_label",
        description_key="api.adapter.mock_image_desc",
        params_model=MockImageParams,
        factory=lambda params: MockImageAlgorithmAdapter(params),
    ),
    "http_json": AdapterSpec(
        name="http_json",
        label_key="api.adapter.http_json_label",
        description_key="api.adapter.http_json_desc",
        params_model=HttpAlgoParams,
        factory=lambda params: HttpAlgorithmAdapter(params, response_mode="json"),
    ),
    "http_image": AdapterSpec(
        name="http_image",
        label_key="api.adapter.http_image_label",
        description_key="api.adapter.http_image_desc",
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
