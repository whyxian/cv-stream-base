from __future__ import annotations

import contextlib
import inspect
import threading
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, ValidationError, field_validator

from cv_stream_base.api.deps import get_locale, verify_api_token
from cv_stream_base.api.responses import ApiCode, ApiError
from cv_stream_base.config import (
    InferenceServiceConfig,
    MultiStreamRuleConfig,
    StreamItemConfig,
    validate_rtsp_url,
)
from cv_stream_base.core.i18n import t
from cv_stream_base.core.pipeline.manager import StreamAlreadyExistsError

router = APIRouter(prefix="/api/streams", tags=["streams"])

_services_update_lock = threading.Lock()
_multi_rules_update_lock = threading.Lock()
_probe_semaphore = threading.BoundedSemaphore(8)


class RtspProbeRequest(BaseModel):
    rtsp_url: str
    transport: Literal["tcp", "udp"] = "tcp"
    timeout_sec: float = Field(default=3.0, ge=0.5, le=15.0)
    stream_id: str | None = None

    @field_validator("rtsp_url")
    @classmethod
    def _check_rtsp_scheme(cls, value: str) -> str:
        return validate_rtsp_url(value)


class StreamImportRequest(BaseModel):
    items: list[StreamItemConfig] = Field(..., max_length=200)
    replace: bool = False


class MultiRulesUpdateRequest(BaseModel):
    items: list[MultiStreamRuleConfig] = Field(..., max_length=200)


class InferenceServicesUpdateRequest(BaseModel):
    items: list[InferenceServiceConfig] = Field(..., max_length=200)


class ItemsResponse(BaseModel):
    items: list[dict[str, Any]]


class StatusItemsResponse(BaseModel):
    status: str
    items: list[dict[str, Any]]


class StreamItemResponse(BaseModel):
    status: str
    item: dict[str, Any]


class StreamStatusResponse(BaseModel):
    status: str
    stream_id: str


class StreamDetailResponse(BaseModel):
    metrics: dict[str, Any]
    play_urls: dict[str, Any]


# 注意：/meta、/probe、/export、/import 等静态路由必须声明在 /{stream_id} 之前，避免被路径参数吞掉
@router.get("/meta", dependencies=[Depends(verify_api_token)])
def get_streams_meta(request: Request, locale: str = Depends(get_locale)) -> dict[str, Any]:
    """返回前端动态配置表单所需的元信息（推理客户端 Schema、单流/跨流规则 Schema、可用编码器等）。"""
    manager = request.app.state.pipeline_manager
    return manager.get_meta(locale=locale)


@router.get("/services", response_model=ItemsResponse, dependencies=[Depends(verify_api_token)])
def list_inference_services(request: Request) -> dict[str, Any]:
    """返回全部已登记的推理服务实例列表（含输出模式 output_mode）。"""
    registry = request.app.state.service_registry
    return {"items": registry.list_services()}


@router.put("/services", response_model=StatusItemsResponse, dependencies=[Depends(verify_api_token)])
def update_inference_services(
    payload: InferenceServicesUpdateRequest,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    """全量保存推理服务至 SQLite 并原子零中断热重载（含引用完整性与规则模式兼容性保护）。"""
    manager = request.app.state.pipeline_manager
    registry = request.app.state.service_registry
    db = request.app.state.db
    log_hub = request.app.state.log_hub
    with _services_update_lock:
        try:
            configured = manager.apply_services_update(payload.items, db=db, locale=locale)
        except (ValueError, KeyError) as exc:
            raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc

    log_hub.get_logger("inference_registry").biz_info(
        message_key="log.biz.services_updated",
        message_params={"count": len(configured)},
    )
    return {"status": "updated", "items": registry.list_services()}


@router.get("/rules/states", response_model=ItemsResponse, dependencies=[Depends(verify_api_token)])
def list_rule_states(
    request: Request,
    stream_id: str | None = Query(default=None, description="Optional stream_id filter"),
) -> dict[str, Any]:
    """返回当前所有活跃后处理状态机的实时快照（单流与跨摄像头规则统一返回）。"""
    state_hub = getattr(request.app.state, "rule_state_hub", None)
    if state_hub is None:
        return {"items": []}
    return {"items": state_hub.list_snapshots(stream_id=stream_id)}


@router.get("/rules/multi", response_model=ItemsResponse, dependencies=[Depends(verify_api_token)])
def list_multi_stream_rules(request: Request) -> dict[str, Any]:
    """返回当前全局跨摄像头规则协调器中已配置的联合规则列表。"""
    coordinator = request.app.state.rule_coordinator
    return {"items": coordinator.list_rules()}


@router.put("/rules/multi", response_model=StatusItemsResponse, dependencies=[Depends(verify_api_token)])
def update_multi_stream_rules(
    payload: MultiRulesUpdateRequest,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    """全量保存跨摄像头联合规则至 SQLite 并立即热重载（不影响正在运行的视频流）。"""
    coordinator = request.app.state.rule_coordinator
    db = request.app.state.db
    log_hub = request.app.state.log_hub
    with _multi_rules_update_lock:
        try:
            validated = coordinator.validate_configs(payload.items, locale=locale)
        except (ValueError, KeyError) as exc:
            raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc

        previous_rules = db.list_multi_rules()
        try:
            db.replace_multi_rules(validated)
            coordinator.configure(validated, locale=locale)
        except Exception as exc:
            with contextlib.suppress(Exception):
                db.replace_multi_rules(previous_rules)
            if isinstance(exc, (ValueError, KeyError)):
                raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc
            raise

    log_hub.get_logger("rule_coordinator").biz_info(
        message_key="log.biz.multi_rules_updated",
        message_params={"count": len(validated)},
    )
    return {"status": "updated", "items": coordinator.list_rules()}


@router.post("/probe", dependencies=[Depends(verify_api_token)])
def probe_rtsp_stream(
    payload: RtspProbeRequest,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    """探测 RTSP 地址连通性并返回源分辨率、帧率与编码格式。"""
    if not _probe_semaphore.acquire(blocking=False):
        raise ApiError(429, ApiCode.RATE_LIMITED, "Too many concurrent RTSP probe requests")
    try:
        manager = request.app.state.pipeline_manager
        probe_kwargs: dict[str, Any] = {
            "transport": payload.transport,
            "timeout_sec": payload.timeout_sec,
            "locale": locale,
        }
        if payload.stream_id is not None and "stream_id" in inspect.signature(manager.probe_rtsp).parameters:
            probe_kwargs["stream_id"] = payload.stream_id
        return manager.probe_rtsp(payload.rtsp_url, **probe_kwargs)
    finally:
        _probe_semaphore.release()


@router.get("/export", response_model=ItemsResponse, dependencies=[Depends(verify_api_token)])
def export_streams(
    request: Request,
    sanitize_password: bool = Query(default=True, description="Mask RTSP credentials in exported URLs"),
) -> dict[str, Any]:
    """导出全部摄像头全量配置（JSON，默认对 RTSP 密码脱敏）。"""
    if not sanitize_password:
        log_hub = getattr(request.app.state, "log_hub", None)
        if log_hub is not None:
            client = request.client
            client_ip = client.host if client is not None else "unknown"
            log_hub.get_logger("api_server").biz_warning(
                "Stream export requested with unmasked RTSP credentials",
                context={"client_ip": client_ip, "sanitize_password": False},
                deduplicate=False,
            )
    manager = request.app.state.pipeline_manager
    return {"items": manager.export_streams(sanitize_password=sanitize_password)}


@router.post("/import", dependencies=[Depends(verify_api_token)])
def import_streams(payload: StreamImportRequest, request: Request) -> dict[str, Any]:
    """批量导入多路摄像头配置并热生效。"""
    manager = request.app.state.pipeline_manager
    try:
        return manager.import_streams(payload.items, replace=payload.replace)
    except (ValueError, KeyError) as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc


@router.get("", response_model=ItemsResponse, dependencies=[Depends(verify_api_token)])
def list_streams(request: Request) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    return {"items": manager.list_streams()}


@router.post("", response_model=StreamItemResponse, dependencies=[Depends(verify_api_token)])
def create_stream(
    payload: StreamItemConfig,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    """新增一路摄像头配置并热启动。"""
    manager = request.app.state.pipeline_manager
    try:
        item = manager.create_stream(payload, locale=locale)
        return {"status": "created", "item": item}
    except StreamAlreadyExistsError as exc:
        raise ApiError(409, ApiCode.STREAM_ALREADY_EXISTS, str(exc)) from exc
    except (ValueError, KeyError) as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc


@router.get("/{stream_id}/config", response_model=StreamItemConfig, dependencies=[Depends(verify_api_token)])
def get_stream_config(
    stream_id: str,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    """获取单路摄像头完整可编辑配置（RTSP 密码已脱敏）。"""
    manager = request.app.state.pipeline_manager
    cfg = manager.get_stream_config(stream_id, sanitize_password=True)
    if cfg is None:
        raise ApiError(
            404,
            ApiCode.STREAM_NOT_FOUND,
            t("api.stream.not_found", locale=locale, stream_id=stream_id),
        )
    return cfg.model_dump()


@router.put("/{stream_id}", response_model=StreamItemResponse, dependencies=[Depends(verify_api_token)])
def update_stream(
    stream_id: str,
    payload: StreamItemConfig,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    """全量更新单路摄像头配置并热生效（失败自动回滚）。"""
    manager = request.app.state.pipeline_manager
    # 以 URL 路径中的 stream_id 为准，并重新走完整 Pydantic 校验防止绕过正则/长度边界
    try:
        fixed = StreamItemConfig.model_validate({**payload.model_dump(), "stream_id": stream_id})
    except ValidationError as exc:
        errors = jsonable_encoder(exc.errors())
        raise ApiError(
            422,
            ApiCode.VALIDATION_ERROR,
            t("api.error.validation_failed", locale=locale),
            data={"errors": errors},
        ) from exc
    try:
        item = manager.upsert_stream(fixed, locale=locale)
        return {"status": "updated", "item": item}
    except (ValueError, KeyError) as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc


@router.delete("/{stream_id}", response_model=StreamStatusResponse, dependencies=[Depends(verify_api_token)])
def delete_stream(
    stream_id: str,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    """停止管线并删除该路摄像头配置。"""
    manager = request.app.state.pipeline_manager
    if not manager.delete_stream(stream_id):
        raise ApiError(
            404,
            ApiCode.STREAM_NOT_FOUND,
            t("api.stream.not_found", locale=locale, stream_id=stream_id),
        )
    return {"status": "deleted", "stream_id": stream_id}


@router.get("/{stream_id}", response_model=StreamDetailResponse, dependencies=[Depends(verify_api_token)])
def get_stream_detail(
    stream_id: str,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    pipeline = manager.get_pipeline(stream_id)
    if pipeline is None:
        raise ApiError(
            404,
            ApiCode.STREAM_NOT_FOUND,
            t("api.stream.not_found", locale=locale, stream_id=stream_id),
        )
    return {
        "metrics": pipeline.get_metrics(),
        "play_urls": pipeline.get_play_urls(),
    }


@router.post("/{stream_id}/restart", response_model=StreamStatusResponse, dependencies=[Depends(verify_api_token)])
def restart_stream(
    stream_id: str,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    try:
        restarted = manager.restart_stream(stream_id)
    except ValueError as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc
    if not restarted:
        raise ApiError(
            404,
            ApiCode.STREAM_NOT_FOUND,
            t("api.stream.not_found", locale=locale, stream_id=stream_id),
        )
    return {"status": "restarted", "stream_id": stream_id}


@router.post("/{stream_id}/stop", response_model=StreamStatusResponse, dependencies=[Depends(verify_api_token)])
def stop_stream(
    stream_id: str,
    request: Request,
    locale: str = Depends(get_locale),
) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    if not manager.stop_stream(stream_id):
        raise ApiError(
            404,
            ApiCode.STREAM_NOT_FOUND,
            t("api.stream.not_found", locale=locale, stream_id=stream_id),
        )
    return {"status": "stopped", "stream_id": stream_id}
