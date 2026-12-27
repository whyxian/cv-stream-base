from __future__ import annotations

import ipaddress
import os
import socket
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


class BizLogConfig(BaseModel):
    enabled: bool = True
    retention_days: int = Field(default=15, ge=1)
    heartbeat_interval_sec: float = 30.0
    dedup_window_sec: float = 10.0
    memory_buffer_size: int = Field(default=200, ge=1)
    write_jsonl: bool = True
    write_sqlite: bool = True


class StorageConfig(BaseModel):
    db_path: str = "data/cv_stream.db"
    events_retention_days: int = Field(default=180, ge=1, le=3650)
    alert_snapshots_enabled: bool = False
    alert_snapshots_dir: str = "data/snapshots"
    alert_snapshots_max_files: int = Field(default=500, ge=10, le=50000)


class DevLogConfig(BaseModel):
    enabled: bool = True
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    retention_days: int = Field(default=30, ge=1)
    max_file_mb: int = 50
    compress_rotated: bool = True
    enable_app_log: bool = True
    enable_error_log: bool = True
    enable_module_logs: bool = True
    console_enabled: bool = True


class AiLogConfig(BaseModel):
    enabled: bool = True
    retention_days: int = Field(default=7, ge=1)
    breadcrumb_limit: int = Field(default=20, ge=1)
    enable_incidents: bool = True
    incident_min_level: Literal["WARNING", "ERROR", "CRITICAL"] = "ERROR"
    incident_cooldown_sec: float = 30.0


class LoggingConfig(BaseModel):
    root_dir: str = "logs"
    biz: BizLogConfig = Field(default_factory=BizLogConfig)
    dev: DevLogConfig = Field(default_factory=DevLogConfig)
    ai: AiLogConfig = Field(default_factory=AiLogConfig)


class MediaMtxConfig(BaseModel):
    rtsp_publish_base: str = "rtsp://127.0.0.1:8554"
    webrtc_public_base: str = "http://127.0.0.1:8889"
    hls_public_base: str = "http://127.0.0.1:8888"
    rtsp_public_base: str = "rtsp://127.0.0.1:8554"


class ReconnectConfig(BaseModel):
    """RTSP 断连指数退避重试参数（max_retries=-1 表示无限重试）。"""

    max_retries: int = -1
    base_delay_sec: float = Field(default=1.0, gt=0.0)
    max_delay_sec: float = Field(default=30.0, gt=0.0)
    backoff_factor: float = Field(default=2.0, ge=1.0)

    @model_validator(mode="after")
    def _check_delay_bounds(self) -> ReconnectConfig:
        if self.max_delay_sec < self.base_delay_sec:
            raise ValueError("max_delay_sec must be >= base_delay_sec")
        return self


class RuleBindingConfig(BaseModel):
    """单路视频流上挂载的一条后处理规则配置。"""

    rule: str
    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


class MultiStreamRuleConfig(BaseModel):
    """跨摄像头联合判定规则配置（挂载在全局 RuleCoordinator 上）。"""

    rule_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str
    rule: str
    stream_ids: list[str] = Field(..., max_length=64)
    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


class InferenceServiceConfig(BaseModel):
    """独立推理服务实例配置（1 个服务 = 1 个确定端点与共享连接池，严格算力与故障隔离）。"""

    service_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str
    driver: str  # 协议驱动名：mock_json / mock_image / http_json / http_image 或自定义协议
    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


def _reject_link_local_host(hostname: str | None) -> None:
    """拒绝云元数据链路本地地址（含非规范 IPv4 编码、IPv4 映射 IPv6 与 6to4），保留内网与回环地址。"""
    if not hostname:
        raise ValueError("URL must include a valid host")
    host = hostname.strip("[]").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # 兼容十进制整数、八进制或十六进制等非规范 IPv4 写法（如 2852039166 / 0xa9fea9fe / 0251.0376.0251.0376）
        try:
            packed = socket.inet_aton(host)
        except OSError:
            return
        ip = ipaddress.IPv4Address(packed)

    if ip.is_link_local:
        raise ValueError(f"Link-local metadata IP is not allowed: {ip}")
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None and mapped.is_link_local:
            raise ValueError(f"Link-local metadata IP is not allowed: {ip}")
        sixtofour = ip.sixtofour
        if sixtofour is not None and sixtofour.is_link_local:
            raise ValueError(f"Link-local metadata IP is not allowed: {ip}")


def validate_rtsp_url(value: str) -> str:
    """校验拉流地址仅允许 rtsp:// 或 rtsps:// 协议、有效主机且非链路本地元数据 IP。"""
    cleaned = value.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("rtsp", "rtsps") or not parsed.netloc:
        raise ValueError("rtsp_url must use rtsp:// or rtsps:// with a valid host")
    _reject_link_local_host(parsed.hostname)
    return cleaned


def validate_http_url(value: str) -> str:
    """校验 HTTP 推理端点仅允许 http:// 或 https:// 协议、有效主机且非链路本地元数据 IP。"""
    cleaned = value.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("endpoint must use http:// or https:// with a valid host")
    _reject_link_local_host(parsed.hostname)
    return cleaned


class StreamItemConfig(BaseModel):
    """单路摄像头的拉流、算法适配器与推流全量配置。"""

    stream_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    station_id: str = Field(default="", max_length=64)
    name: str
    rtsp_url: str
    enabled: bool = True
    target_fps: float = Field(default=12.0, gt=0.0, le=120.0)
    width: int | None = Field(default=1280, gt=0, le=7680)
    height: int | None = Field(default=720, gt=0, le=4320)
    aspect_mode: Literal["keep", "stretch", "letterbox", "center_crop"] = "letterbox"
    transport: Literal["tcp", "udp"] = "tcp"
    read_timeout_sec: float = Field(default=5.0, gt=0.0, le=120.0)
    reconnect: ReconnectConfig = Field(default_factory=ReconnectConfig)
    publish_enabled: bool = True
    publish_fps: float = Field(default=12.0, gt=0.0, le=120.0)
    publish_width: int = Field(default=1280, gt=0, le=7680)
    publish_height: int = Field(default=720, gt=0, le=4320)
    publish_bitrate: str = Field(default="2M", pattern=r"^\d+[kKmM]?$")
    publish_encoder: Literal["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_videotoolbox"] = "auto"
    inference_service_id: str = "svc_mock_json"
    rules: list[RuleBindingConfig] = Field(default_factory=list, max_length=32)

    @field_validator("rtsp_url")
    @classmethod
    def _check_rtsp_scheme(cls, value: str) -> str:
        return validate_rtsp_url(value)


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"  # noqa: S104 - 服务默认监听全网卡以便容器与边缘网关暴露端口
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: list[str] = Field(default_factory=lambda: ["*"])
    api_token: str = ""


class AppSettings(BaseModel):
    app_name: str = "cv-stream-base"
    locale: Literal["zh-CN", "en-US"] = "zh-CN"
    server: ServerConfig = Field(default_factory=ServerConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    mediamtx: MediaMtxConfig = Field(default_factory=MediaMtxConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    ffmpeg_bin: str = "ffmpeg"
    inference_services: list[InferenceServiceConfig] = Field(default_factory=list)
    streams: list[StreamItemConfig] = Field(default_factory=list)
    multi_stream_rules: list[MultiStreamRuleConfig] = Field(default_factory=list)


def load_settings(config_path: str | Path | None = None) -> AppSettings:
    """从 YAML 文件加载应用配置，未找到默认文件时回退到内置默认配置。"""
    # 1) 未显式指定路径时，依次在当前工作目录与项目根目录下探测默认 settings.yaml
    if config_path is None:
        default_candidates = [
            Path("config/settings.yaml"),
            Path(__file__).resolve().parents[2] / "config" / "settings.yaml",
        ]
        for candidate in default_candidates:
            if candidate.exists():
                config_path = candidate
                break

    # 2) 未探测到默认文件则回退内置默认值；若调用方显式传参但文件缺失则立即报错
    if config_path is None:
        settings = AppSettings()
    else:
        path = Path(config_path)
        if not path.exists():
            raise FileNotFoundError(f"Settings file not found: {path}")

        # 3) 解析 YAML 并通过 Pydantic 校验为强类型配置对象
        with path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}

        settings = AppSettings.model_validate(raw)

    # 4) 无论是否找到 settings.yaml，均应用环境变量覆盖（便于 Docker/K8s 部署）
    if v := os.getenv("CV_MEDIAMTX_RTSP_PUBLISH_BASE"):
        settings.mediamtx.rtsp_publish_base = v
        # 容器内若默认配置指向宿主机 127.0.0.1:8554 的 Mock 流，自动改写为容器内网关地址
        for s in settings.streams:
            if s.rtsp_url.startswith("rtsp://127.0.0.1:8554/"):
                s.rtsp_url = s.rtsp_url.replace("rtsp://127.0.0.1:8554", v.rstrip("/"), 1)
    if v := os.getenv("CV_MEDIAMTX_WEBRTC_PUBLIC_BASE"):
        settings.mediamtx.webrtc_public_base = v
    if v := os.getenv("CV_MEDIAMTX_HLS_PUBLIC_BASE"):
        settings.mediamtx.hls_public_base = v
    if v := os.getenv("CV_MEDIAMTX_RTSP_PUBLIC_BASE"):
        settings.mediamtx.rtsp_public_base = v
    if v := os.getenv("CV_STORAGE_DB_PATH"):
        settings.storage.db_path = v
    if v := os.getenv("CV_LOG_ROOT_DIR"):
        settings.logging.root_dir = v
    api_token = os.getenv("CV_API_TOKEN") or os.getenv("CV_SERVER_API_TOKEN")
    if api_token:
        settings.server.api_token = api_token
    if v := os.getenv("CV_LOCALE"):
        from cv_stream_base.core.i18n import normalize_locale

        settings.locale = normalize_locale(v)  # type: ignore[assignment]

    return settings
