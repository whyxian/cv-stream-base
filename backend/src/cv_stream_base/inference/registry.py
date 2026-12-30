from __future__ import annotations

import contextlib
import threading
import warnings
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from cv_stream_base.config import InferenceServiceConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.logging import sanitize_url
from cv_stream_base.core.pipeline.models import AlgoResult
from cv_stream_base.inference.base import (
    DisplaySpec,
    InferenceClient,
    InferenceFactory,
    InferenceSpec,
    invoke_client_batch,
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
    return b, g, r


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


_MASKED_VALUE = "***"


def _is_sensitive_header(name: str) -> bool:
    """判断请求头名称是否包含敏感凭据（含 Authorization / Cookie / Token / Secret / Key / Password 等）。"""
    lower = name.strip().lower()
    if lower in {"authorization", "proxy-authorization", "x-api-key"}:
        return True
    return any(
        marker in lower for marker in ("token", "secret", "key", "cookie", "password", "passwd", "auth", "session")
    )


def _mask_service_dump(dumped: dict[str, Any]) -> dict[str, Any]:
    """对序列化后的服务配置中的敏感请求头与 endpoint URL 凭据进行脱敏。"""
    params = dumped.get("params")
    if not isinstance(params, dict):
        return dumped
    updated_params = dict(params)
    changed = False
    raw_headers = params.get("headers")
    if isinstance(raw_headers, dict) and raw_headers:
        updated_params["headers"] = {
            k: (_MASKED_VALUE if _is_sensitive_header(str(k)) else v) for k, v in raw_headers.items()
        }
        changed = True
    endpoint = params.get("endpoint")
    if isinstance(endpoint, str) and endpoint:
        masked_ep = sanitize_url(endpoint)
        if masked_ep != endpoint:
            updated_params["endpoint"] = masked_ep
            changed = True
    return {**dumped, "params": updated_params} if changed else dumped


def _restore_masked_headers(
    cfg: InferenceServiceConfig,
    old_entry: _ManagedService | None,
) -> InferenceServiceConfig:
    """当更新请求中的敏感请求头仍为掩码 '***' 或 endpoint 仍为脱敏 URL 时，保留既有运行态中的真实凭据。"""
    if old_entry is None:
        return cfg
    updated_params = dict(cfg.params)
    changed = False
    new_headers = cfg.params.get("headers")
    old_headers = old_entry.config.params.get("headers")
    if isinstance(new_headers, dict) and isinstance(old_headers, dict):
        old_headers_ci = {str(k).strip().lower(): v for k, v in old_headers.items()}
        restored = dict(new_headers)
        headers_changed = False
        for key, val in new_headers.items():
            lower_key = str(key).strip().lower()
            if _is_sensitive_header(str(key)) and val == _MASKED_VALUE and lower_key in old_headers_ci:
                restored[key] = old_headers_ci[lower_key]
                headers_changed = True
        if headers_changed:
            updated_params["headers"] = restored
            changed = True
    new_ep = cfg.params.get("endpoint")
    old_ep = old_entry.config.params.get("endpoint")
    if isinstance(new_ep, str) and isinstance(old_ep, str) and new_ep != old_ep and new_ep == sanitize_url(old_ep):
        updated_params["endpoint"] = old_ep
        changed = True
    if not changed:
        return cfg
    return cfg.model_copy(update={"params": updated_params})


@dataclass
class _ManagedService:
    config: InferenceServiceConfig
    output_mode: Literal["json", "image"]
    client: InferenceClient | None
    display_map: dict[str, DisplaySpec]
    lock: threading.Lock = field(default_factory=threading.Lock)
    in_flight: int = 0
    retired: bool = False
    closed: bool = False


def _retire_service(entry: _ManagedService) -> None:
    """标记旧服务实例为已退役；仅当在途推理数为 0 且尚未关闭时关闭底层客户端（幂等）。"""
    client_to_close: InferenceClient | None = None
    with entry.lock:
        entry.retired = True
        if entry.in_flight == 0 and not entry.closed and entry.client is not None:
            entry.closed = True
            client_to_close = entry.client
    if client_to_close is not None:
        with contextlib.suppress(Exception):
            client_to_close.close()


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
        return self._registry.infer(self._service_id, packet)

    def process_batch(self, packets: Sequence[FramePacket]) -> AlgoResult:
        return self._registry.infer(self._service_id, packets)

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
        self._configure_lock = threading.Lock()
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

    def preview_configure(
        self,
        configs: list[InferenceServiceConfig],
        *,
        locale: str | None = None,
    ) -> list[InferenceServiceConfig]:
        """校验配置并还原掩码 '***' 请求头，不修改当前运行态（供持久化前预览与防掩码落库使用）。"""
        normalized = self.validate_configs(configs, locale=locale)
        with self._lock:
            current_map = dict(self._services)
        return [_restore_masked_headers(raw_cfg, current_map.get(raw_cfg.service_id)) for raw_cfg in normalized]

    def configure(
        self,
        configs: list[InferenceServiceConfig],
        *,
        locale: str | None = None,
    ) -> list[InferenceServiceConfig]:
        """按 service_id 增量热重载推理服务：未变更服务直接复用客户端，退役旧客户端待在途请求归零后关闭。"""
        normalized = self.validate_configs(configs, locale=locale)
        with self._configure_lock:
            with self._lock:
                current_map = dict(self._services)

            next_map: dict[str, _ManagedService] = {}
            retired_entries: list[_ManagedService] = []
            newly_created: list[InferenceClient] = []
            resolved_configs: list[InferenceServiceConfig] = []
            reused_config_updates: list[tuple[_ManagedService, InferenceServiceConfig]] = []

            try:
                # 1) 增量比对：保留掩码请求头后，driver/enabled/params 均未变化时直接复用既有连接池
                for raw_cfg in normalized:
                    old_entry = current_map.get(raw_cfg.service_id)
                    cfg = _restore_masked_headers(raw_cfg, old_entry)
                    resolved_configs.append(cfg)
                    if (
                        old_entry is not None
                        and old_entry.config.driver == cfg.driver
                        and old_entry.config.enabled == cfg.enabled
                        and old_entry.config.params == cfg.params
                    ):
                        # 延后到所有新驱动实例化成功后再提交配置更新，避免部分失败时污染运行态
                        reused_config_updates.append((old_entry, cfg))
                        next_map[cfg.service_id] = old_entry
                        continue

                    spec = self._specs.get(cfg.driver)
                    output_mode: Literal["json", "image"] = spec.output_mode if spec else "json"
                    client = self._factories[cfg.driver](cfg.params) if cfg.enabled else None
                    if client is not None:
                        newly_created.append(client)
                    next_map[cfg.service_id] = _ManagedService(
                        config=cfg,
                        output_mode=output_mode,
                        client=client,
                        display_map=dict(spec.display_map) if spec is not None else {},
                    )
                    if old_entry is not None:
                        retired_entries.append(old_entry)
            except Exception:
                # 部分实例化失败时清理本次新建的所有客户端，防止连接池泄漏
                for client in newly_created:
                    with contextlib.suppress(Exception):
                        client.close()
                raise

            # 2) 收集本次被移除的服务
            for sid, old_entry in current_map.items():
                if sid not in next_map:
                    retired_entries.append(old_entry)

            with self._lock:
                for entry, updated_cfg in reused_config_updates:
                    entry.config = updated_cfg
                self._services = next_map

            # 3) 退役被替换或删除的旧服务（in_flight == 0 时立即关闭，否则由最后退出推理的线程关闭）
            for old in retired_entries:
                _retire_service(old)

        return resolved_configs

    def get_service(self, service_id: str) -> InferenceServiceConfig | None:
        with self._lock:
            entry = self._services.get(service_id)
            return entry.config if entry else None

    def get_output_mode(self, service_id: str) -> Literal["json", "image"] | None:
        with self._lock:
            entry = self._services.get(service_id)
            return entry.output_mode if entry else None

    def get_client(self, service_id: str) -> InferenceClient | None:
        """已弃用：请改用 `acquire_runtime()` 上下文管理器以获得在途引用计数保护。"""
        warnings.warn(
            "InferenceServiceRegistry.get_client() is deprecated; use acquire_runtime() instead",
            DeprecationWarning,
            stacklevel=2,
        )
        with self._lock:
            entry = self._services.get(service_id)
            if entry is None or not entry.config.enabled:
                return None
            return entry.client

    @contextlib.contextmanager
    def acquire_runtime(self, service_id: str) -> Iterator[tuple[InferenceClient | None, dict[str, DisplaySpec]]]:
        """原子获取共享推理客户端并维护在途引用计数，保障热重载期间正在推理的请求不被提前关闭。"""
        acquired_entry: _ManagedService | None = None
        client: InferenceClient | None = None
        display_map: dict[str, DisplaySpec] = {}

        with self._lock:
            entry = self._services.get(service_id)
            if entry is not None and entry.config.enabled and entry.client is not None:
                with entry.lock:
                    if not entry.retired:
                        entry.in_flight += 1
                        acquired_entry = entry
                        client = entry.client
                        display_map = entry.display_map

        try:
            yield client, display_map
        finally:
            if acquired_entry is not None:
                client_to_close: InferenceClient | None = None
                with acquired_entry.lock:
                    acquired_entry.in_flight = max(0, acquired_entry.in_flight - 1)
                    if (
                        acquired_entry.retired
                        and acquired_entry.in_flight == 0
                        and not acquired_entry.closed
                        and acquired_entry.client is not None
                    ):
                        acquired_entry.closed = True
                        client_to_close = acquired_entry.client
                if client_to_close is not None:
                    with contextlib.suppress(Exception):
                        client_to_close.close()

    def get_runtime(self, service_id: str) -> tuple[InferenceClient | None, dict[str, DisplaySpec]]:
        """已弃用：请改用 `acquire_runtime()` 上下文管理器以获得在途引用计数保护。"""
        warnings.warn(
            "InferenceServiceRegistry.get_runtime() is deprecated; use acquire_runtime() instead",
            DeprecationWarning,
            stacklevel=2,
        )
        with self._lock:
            entry = self._services.get(service_id)
            if entry is None or not entry.config.enabled:
                return None, {}
            return entry.client, entry.display_map

    def get_proxy(self, service_id: str) -> ManagedInferenceProxy:
        return ManagedInferenceProxy(self, service_id)

    def infer(self, service_id: str, packets: FramePacket | Sequence[FramePacket]) -> AlgoResult:
        """统一单帧/批量推理入口：共享连接池、熔断保护、在途引用计数与 DISPLAY_MAP 翻译。"""
        with self.acquire_runtime(service_id) as (client, display_map):
            if client is None:
                raise RuntimeError(f"Inference service unavailable or disabled: {service_id}")
            if isinstance(packets, FramePacket):
                result = client.process(packets)
            else:
                result = invoke_client_batch(client, packets)
            return apply_display_map(result, display_map)

    def list_services(self) -> list[dict[str, Any]]:
        """返回全部已登记推理服务配置及其输出模式（敏感请求头值已脱敏为 '***'）。"""
        with self._lock:
            return [
                {
                    **_mask_service_dump(entry.config.model_dump()),
                    "output_mode": entry.output_mode,
                }
                for entry in self._services.values()
            ]

    def close(self) -> None:
        with self._configure_lock:
            with self._lock:
                entries = list(self._services.values())
                self._services.clear()
            for entry in entries:
                _retire_service(entry)
