from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass
from typing import Any, Literal

from cv_stream_base.config import InferenceServiceConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult
from cv_stream_base.inference.base import (
    DisplaySpec,
    InferenceClient,
    InferenceFactory,
    InferenceSpec,
)


def _hex_to_bgr(color: str) -> tuple[int, int, int] | None:
    """将 '#rrggbb' 十六进制颜色转换为 OpenCV 使用的 (B, G, R) 元组；非法格式返回 None。"""
    cleaned = color.strip().lstrip("#")
    if len(cleaned) != 6:
        return None
    try:
        r = int(cleaned[0:2], 16)
        g = int(cleaned[2:4], 16)
        b = int(cleaned[4:6], 16)
    except ValueError:
        return None
    return (b, g, r)


def apply_display_map(
    result: AlgoResult,
    display_map: dict[str, DisplaySpec],
    *,
    locale: str | None = None,
) -> AlgoResult:
    """
    在推理出口统一翻译 Detection 的两个标准字段（label 与 state），并按需填充边框颜色。
    状态色优先级高于类别通用色（例如“人员 + 未戴安全帽”取红色状态框），翻译 100% 封闭在 inference/ 边界内。
    """
    if not display_map or not result.detections:
        return result

    for det in result.detections:
        # 1) 翻译标准字段 1：目标类别 label
        label_spec = display_map.get(det.label)
        if label_spec is not None:
            if not det.display_label:
                det.display_label = label_spec.resolve(locale=locale) or None
            if det.color is None and label_spec.color:
                det.color = _hex_to_bgr(label_spec.color)

        # 2) 翻译标准字段 2：目标状态 state（状态色优先级高于类别色）
        if det.state:
            state_spec = display_map.get(det.state)
            if state_spec is not None:
                if not det.display_state:
                    det.display_state = state_spec.resolve(locale=locale) or None
                if state_spec.color:
                    bgr = _hex_to_bgr(state_spec.color)
                    if bgr is not None:
                        det.color = bgr

    return result


@dataclass
class _ManagedService:
    config: InferenceServiceConfig
    output_mode: Literal["json", "image"]
    client: InferenceClient | None
    display_map: dict[str, DisplaySpec]


class ManagedInferenceProxy:
    """
    轻量推理代理（供 StreamPipeline 持有）：
    每次 process(packet) 动态从 InferenceServiceRegistry 解析当前服务对应的共享 InferenceClient，
    因此修改推理服务地址/超时/JPEG 质量时，所有已绑定摄像头下一帧立即生效，无需重启 RTSP/FFmpeg。
    """

    def __init__(self, registry: InferenceServiceRegistry, service_id: str) -> None:
        self._registry = registry
        self._service_id = service_id

    @property
    def service_id(self) -> str:
        return self._service_id

    def process(self, packet: FramePacket) -> AlgoResult:
        client, display_map = self._registry.get_runtime(self._service_id)
        if client is None:
            raise RuntimeError(f"Inference service unavailable or disabled: {self._service_id}")
        result = client.process(packet)
        return apply_display_map(result, display_map)

    def close(self) -> None:
        # 底层连接池由 InferenceServiceRegistry 统一生命周期管理，单路管线关闭时不关闭共享客户端
        return None


class InferenceServiceRegistry:
    """
    全局推理服务注册表（1 个服务 = 1 个确定端点与共享连接池，严格算力与故障隔离）：
    支持 SQLite 持久化加载、多路摄像头共享连接池以及原子无中断热重载。
    """

    def __init__(
        self,
        *,
        driver_factories: dict[str, InferenceFactory],
        driver_specs: dict[str, InferenceSpec] | None = None,
    ) -> None:
        self._factories = dict(driver_factories)
        self._specs = dict(driver_specs or {})
        self._lock = threading.RLock()
        self._services: dict[str, _ManagedService] = {}

    def validate_configs(
        self,
        configs: list[InferenceServiceConfig],
        *,
        locale: str | None = None,
    ) -> list[InferenceServiceConfig]:
        """校验全量推理服务配置（唯一性、协议驱动存在性及 Pydantic 参数校验），不修改当前运行态。"""
        seen_ids: set[str] = set()
        normalized: list[InferenceServiceConfig] = []
        for cfg in configs:
            if not cfg.service_id or cfg.service_id in seen_ids:
                raise ValueError(t("api.service.duplicate_id", locale=locale, service_id=cfg.service_id))
            seen_ids.add(cfg.service_id)
            if cfg.driver not in self._factories:
                raise ValueError(t("api.service.driver_not_found", locale=locale, driver=cfg.driver))
            spec = self._specs.get(cfg.driver)
            validated_params = (
                spec.params_model.model_validate(cfg.params).model_dump() if spec is not None else dict(cfg.params)
            )
            normalized.append(cfg.model_copy(update={"params": validated_params}))
        return normalized

    def configure(
        self,
        configs: list[InferenceServiceConfig],
        *,
        locale: str | None = None,
    ) -> list[InferenceServiceConfig]:
        """原子热重载全部推理服务：先实例化新客户端再切换引用，最后安全关闭被替换的旧客户端。"""
        normalized = self.validate_configs(configs, locale=locale)
        next_map: dict[str, _ManagedService] = {}
        for cfg in normalized:
            spec = self._specs.get(cfg.driver)
            output_mode: Literal["json", "image"] = spec.output_mode if spec else "json"
            client = self._factories[cfg.driver](cfg.params) if cfg.enabled else None
            next_map[cfg.service_id] = _ManagedService(
                config=cfg,
                output_mode=output_mode,
                client=client,
                display_map=dict(spec.display_map) if spec is not None else {},
            )

        with self._lock:
            old_services = list(self._services.values())
            self._services = next_map

        # 替换完成后统一关闭旧连接池，避免热切期间阻塞正在推理的线程
        for old in old_services:
            if old.client is not None:
                with contextlib.suppress(Exception):
                    old.client.close()

        return normalized

    def get_service(self, service_id: str) -> InferenceServiceConfig | None:
        with self._lock:
            entry = self._services.get(service_id)
            return entry.config if entry else None

    def get_output_mode(self, service_id: str) -> Literal["json", "image"] | None:
        with self._lock:
            entry = self._services.get(service_id)
            return entry.output_mode if entry else None

    def get_client(self, service_id: str) -> InferenceClient | None:
        client, _ = self.get_runtime(service_id)
        return client

    def get_runtime(self, service_id: str) -> tuple[InferenceClient | None, dict[str, DisplaySpec]]:
        """原子获取当前服务对应的共享推理客户端与驱动级展示映射字典。"""
        with self._lock:
            entry = self._services.get(service_id)
            if entry is None or not entry.config.enabled:
                return None, {}
            return entry.client, entry.display_map

    def get_proxy(self, service_id: str) -> ManagedInferenceProxy:
        return ManagedInferenceProxy(self, service_id)

    def list_services(self) -> list[dict[str, Any]]:
        """返回全部已登记推理服务配置及其输出模式（供前端配置中心展示与绑定）。"""
        with self._lock:
            return [
                {
                    **entry.config.model_dump(),
                    "output_mode": entry.output_mode,
                }
                for entry in self._services.values()
            ]

    def close(self) -> None:
        with self._lock:
            entries = list(self._services.values())
            self._services.clear()
        for entry in entries:
            if entry.client is not None:
                with contextlib.suppress(Exception):
                    entry.client.close()
