from __future__ import annotations

import argparse
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from cv_stream_base import __version__
from cv_stream_base.api import (
    REQUEST_ID_HEADER,
    logs_router,
    register_exception_handlers,
    register_request_id_middleware,
    stats_router,
    streams_router,
)
from cv_stream_base.api.deps import verify_api_token
from cv_stream_base.config import AppSettings, InferenceServiceConfig, load_settings
from cv_stream_base.core.i18n import set_default_locale
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline import InferenceFactory, OverlayLayer, PipelineManager
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.inference import (
    BUILTIN_INFERENCE_CLIENTS,
    BUILTIN_INFERENCE_SPECS,
    AsyncInferenceDispatcher,
    InferenceServiceRegistry,
    InferenceSpec,
)
from cv_stream_base.rules import (
    BUILTIN_MULTI_RULE_SPECS,
    BUILTIN_SINGLE_RULE_SPECS,
    RuleCoordinator,
    RuleSpec,
    RuleStateHub,
)


def _builtin_default_services() -> list[InferenceServiceConfig]:
    """当未在 settings.yaml 中显式提供推理服务时，自动播种两套内置示例推理服务。"""
    return [
        InferenceServiceConfig(
            service_id="svc_mock_json",
            name="Mock JSON Detector",
            driver="mock_json",
            enabled=True,
            params={"alert_every_frames": 60, "alert_burst_frames": 5},
        ),
        InferenceServiceConfig(
            service_id="svc_mock_image",
            name="Mock Image Detector",
            driver="mock_image",
            enabled=True,
            params={"defect_interval_frames": 45},
        ),
    ]


def _env_flag_enabled(name: str, *, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


_MODULE_LOGGER = logging.getLogger(__name__)


def _try_load_demo_bundle(enable_demos: bool | None) -> Any | None:
    """按开关软加载独立 demos 包；删除 demos/ 目录、关闭开关或加载异常时返回 None，不阻断主服务启动。"""
    enabled = _env_flag_enabled("CV_ENABLE_DEMOS", default=True) if enable_demos is None else enable_demos
    if not enabled:
        return None
    try:
        from cv_stream_base.demos import load_demo_bundle

        return load_demo_bundle()
    except ImportError:
        return None
    except Exception:
        _MODULE_LOGGER.exception("Failed to load demo bundle; continuing without demos")
        return None


def _run_guarded(step: Callable[[], Any], *, label: str, sys_log: Any | None = None) -> None:
    """隔离停机/辅助步骤异常，避免前序失败阻断后续 flush/close/db.close 清理链。"""
    try:
        step()
    except Exception as exc:
        if sys_log is not None:
            with contextlib.suppress(Exception):
                sys_log.dev_error(f"{label} failed during lifecycle handling", exc=exc)
        else:
            _MODULE_LOGGER.exception("%s failed during lifecycle handling", label)


def create_app(
    settings: AppSettings | None = None,
    *,
    extra_inferences: dict[str, InferenceFactory] | None = None,
    extra_inference_specs: dict[str, InferenceSpec] | None = None,
    extra_single_rules: dict[str, RuleSpec] | None = None,
    extra_multi_rules: dict[str, RuleSpec] | None = None,
    extra_overlay_layers: Sequence[OverlayLayer] | None = None,
    auto_start_streams: bool = True,
    enable_demos: bool | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    set_default_locale(cfg.locale)
    demo_bundle = _try_load_demo_bundle(enable_demos)
    demo_inf_specs: dict[str, InferenceSpec] = dict(demo_bundle.inference_specs) if demo_bundle else {}
    demo_single_rules: dict[str, RuleSpec] = dict(demo_bundle.single_rule_specs) if demo_bundle else {}
    demo_multi_rules: dict[str, RuleSpec] = dict(demo_bundle.multi_rule_specs) if demo_bundle else {}
    demo_layers: tuple[OverlayLayer, ...] = tuple(demo_bundle.overlay_layers) if demo_bundle else ()

    inference_specs = {**BUILTIN_INFERENCE_SPECS, **demo_inf_specs, **(extra_inference_specs or {})}
    inferences = {
        **BUILTIN_INFERENCE_CLIENTS,
        **{k: spec.factory for k, spec in demo_inf_specs.items()},
        **{k: spec.factory for k, spec in (extra_inference_specs or {}).items()},
        **(extra_inferences or {}),
    }
    single_rule_specs = {**BUILTIN_SINGLE_RULE_SPECS, **demo_single_rules, **(extra_single_rules or {})}
    multi_rule_specs = {**BUILTIN_MULTI_RULE_SPECS, **demo_multi_rules, **(extra_multi_rules or {})}
    merged_overlay_layers: tuple[OverlayLayer, ...] = (*demo_layers, *(extra_overlay_layers or ()))

    def _filter_available_defaults(
        raw_services: list[InferenceServiceConfig],
        raw_multi_rules: list[Any],
        sys_log: Any,
    ) -> tuple[list[InferenceServiceConfig], list[Any]]:
        """当 Demo 关闭或扩展包缺失时，自动跳过未注册的 demo_* 驱动服务与规则，防止默认配置冷启动崩溃。"""
        services = [s for s in raw_services if s.driver in inferences]
        skipped_svcs = {s.service_id for s in raw_services if s.driver not in inferences}
        if skipped_svcs:
            with contextlib.suppress(Exception):
                sys_log.dev_warning(
                    f"Skipping unregistered inference services: {', '.join(sorted(skipped_svcs))}",
                )
        multi_rules = [r for r in raw_multi_rules if r.rule in multi_rule_specs]
        skipped_rules = [r.rule_id for r in raw_multi_rules if r.rule not in multi_rule_specs]
        if skipped_rules:
            with contextlib.suppress(Exception):
                sys_log.dev_warning(
                    f"Skipping unregistered multi-stream rules: {', '.join(sorted(skipped_rules))}",
                )
        return services, multi_rules

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        db: AppDatabase | None = None
        log_hub: LogHub | None = None
        sys_log: Any | None = None
        service_registry: InferenceServiceRegistry | None = None
        inference_dispatcher: AsyncInferenceDispatcher | None = None
        manager: PipelineManager | None = None
        try:
            # 1) 按依赖顺序初始化核心组件：SQLite -> LogHub -> 可选 Demo 播种 -> InferenceServiceRegistry -> RuleCoordinator -> PipelineManager
            db = AppDatabase(cfg.storage.db_path)
            log_hub = LogHub(cfg.logging, db=db, events_retention_days=cfg.storage.events_retention_days)
            sys_log = log_hub.get_logger("api_server")
            if demo_bundle is not None and demo_bundle.seed_on_startup is not None and auto_start_streams:
                seed_fn = demo_bundle.seed_on_startup
                _run_guarded(lambda: seed_fn(db), label="Demo startup seeding", sys_log=sys_log)

            service_registry = InferenceServiceRegistry(
                driver_factories=inferences,
                driver_specs=inference_specs,
            )
            default_services, default_multi_rules = _filter_available_defaults(
                cfg.inference_services or _builtin_default_services(),
                cfg.multi_stream_rules,
                sys_log,
            )
            db.seed_inference_services_if_empty(default_services)
            stored_services = [s for s in db.list_inference_services() if s.driver in inferences]
            service_registry.configure(stored_services)

            rule_state_hub = RuleStateHub()
            inference_dispatcher = AsyncInferenceDispatcher(service_registry, log_hub=log_hub)

            def _resolve_station(stream_id: str) -> str:
                if db is None:
                    return stream_id
                st = db.get_stream(stream_id)
                if st is not None and st.station_id.strip():
                    return st.station_id.strip()
                return stream_id

            coordinator = RuleCoordinator(
                multi_rule_specs=multi_rule_specs,
                log_hub=log_hub,
                db=db,
                rule_state_hub=rule_state_hub,
                inference_dispatcher=inference_dispatcher,
                station_resolver=_resolve_station,
            )
            db.seed_multi_rules_if_empty(default_multi_rules)
            stored_multi_rules = [r for r in db.list_multi_rules() if r.rule in multi_rule_specs]
            coordinator.configure(stored_multi_rules)

            # 若关闭 Demo 且默认 settings.yaml 指向 demo_* 服务，跳过对应默认流播种避免启动失败
            valid_service_ids = {s.service_id for s in stored_services}
            safe_cfg = cfg
            if any(st.inference_service_id not in valid_service_ids for st in cfg.streams):
                filtered_streams = [st for st in cfg.streams if st.inference_service_id in valid_service_ids]
                safe_cfg = cfg.model_copy(update={"streams": filtered_streams})

            manager = PipelineManager(
                safe_cfg,
                log_hub,
                service_registry,
                db=db,
                inference_specs=inference_specs,
                single_rule_specs=single_rule_specs,
                multi_rule_specs=multi_rule_specs,
                rule_coordinator=coordinator,
                rule_state_hub=rule_state_hub,
                inference_dispatcher=inference_dispatcher,
                extra_overlay_layers=merged_overlay_layers or None,
            )

            fastapi_app.state.settings = safe_cfg
            fastapi_app.state.db = db
            fastapi_app.state.log_hub = log_hub
            fastapi_app.state.service_registry = service_registry
            fastapi_app.state.inference_dispatcher = inference_dispatcher
            fastapi_app.state.rule_coordinator = coordinator
            fastapi_app.state.rule_state_hub = rule_state_hub
            fastapi_app.state.pipeline_manager = manager

            # 2) 按需自动拉起已启用的视频流管线（单测场景可通过 auto_start_streams=False 关闭）
            sys_log.biz_info(
                message_key="log.biz.system_started",
                message_params={"app_name": cfg.app_name},
            )
            if auto_start_streams:
                manager.start_all()

            yield
        finally:
            # 3) 按逆序优雅停机且每步独立异常隔离：无论启动失败还是正常退出，保证 flush/close/db.close 必然执行
            if sys_log is not None:
                with contextlib.suppress(Exception):
                    sys_log.biz_info(
                        message_key="log.biz.system_stopping",
                        message_params={"app_name": cfg.app_name},
                    )
            if manager is not None:
                _run_guarded(manager.stop_all, label="PipelineManager.stop_all", sys_log=sys_log)
            if inference_dispatcher is not None:
                _run_guarded(
                    inference_dispatcher.close,
                    label="AsyncInferenceDispatcher.close",
                    sys_log=sys_log,
                )
            if service_registry is not None:
                _run_guarded(service_registry.close, label="InferenceServiceRegistry.close", sys_log=sys_log)
            if log_hub is not None:
                with contextlib.suppress(Exception):
                    log_hub.flush()
                with contextlib.suppress(Exception):
                    log_hub.close()
            if db is not None:
                with contextlib.suppress(Exception):
                    db.close()

    app = FastAPI(
        title=cfg.app_name,
        version=__version__,
        lifespan=lifespan,
    )
    register_exception_handlers(app)
    register_request_id_middleware(app)
    cast(Any, app).add_middleware(
        CORSMiddleware,
        allow_origins=cfg.server.cors_origins,
        allow_credentials="*" not in cfg.server.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER],
    )

    app.include_router(streams_router)
    app.include_router(logs_router)
    app.include_router(stats_router)

    class HealthResponse(BaseModel):
        status: str
        app: str
        version: str
        db_ok: bool
        log_writer_alive: bool
        streams_total: int
        streams_running: int

    class AuthVerifyResponse(BaseModel):
        ok: bool

    @app.get("/api/health", tags=["system"], response_model=HealthResponse)
    def health(request: Request) -> JSONResponse:
        db = getattr(request.app.state, "db", None)
        log_hub = getattr(request.app.state, "log_hub", None)
        manager = getattr(request.app.state, "pipeline_manager", None)

        health_fn = getattr(db, "health_check", None) if db is not None else None
        db_ok = bool(health_fn()) if callable(health_fn) else (db is not None)

        writer_fn = getattr(log_hub, "is_writer_alive", None) if log_hub is not None else None
        writer_ok = bool(writer_fn()) if callable(writer_fn) else (log_hub is not None)

        streams = manager.list_streams() if manager is not None else []
        streams_total = len(streams)
        streams_running = sum(1 for item in streams if item.get("running"))

        healthy = db_ok and writer_ok
        payload = {
            "status": "ok" if healthy else "degraded",
            "app": cfg.app_name,
            "version": __version__,
            "db_ok": db_ok,
            "log_writer_alive": writer_ok,
            "streams_total": streams_total,
            "streams_running": streams_running,
        }
        return JSONResponse(
            status_code=200 if healthy else 503,
            content=payload,
        )

    @app.get(
        "/api/auth/verify",
        tags=["system"],
        response_model=AuthVerifyResponse,
        dependencies=[Depends(verify_api_token)],
    )
    def verify_auth() -> dict[str, bool]:
        """校验 API Token 是否有效，供前端连接配置弹窗探测鉴权状态。"""
        return {"ok": True}

    @app.get(
        "/api/metrics", tags=["system"], response_class=PlainTextResponse, dependencies=[Depends(verify_api_token)]
    )
    def metrics(request: Request) -> PlainTextResponse:
        db = getattr(request.app.state, "db", None)
        log_hub = getattr(request.app.state, "log_hub", None)
        manager: PipelineManager | None = getattr(request.app.state, "pipeline_manager", None)

        health_fn = getattr(db, "health_check", None) if db is not None else None
        db_ok = 1 if (bool(health_fn()) if callable(health_fn) else (db is not None)) else 0

        writer_fn = getattr(log_hub, "is_writer_alive", None) if log_hub is not None else None
        writer_ok = 1 if (bool(writer_fn()) if callable(writer_fn) else (log_hub is not None)) else 0
        dropped_logs = int(getattr(log_hub, "dropped_count", 0) or 0) if log_hub is not None else 0
        dropped_events = int(getattr(log_hub, "event_dropped_count", 0) or 0) if log_hub is not None else 0

        streams = manager.list_streams() if manager is not None else []
        streams_total = len(streams)
        streams_running = sum(1 for item in streams if item.get("running"))

        lines = [
            "# HELP cv_db_healthy Whether SQLite database health check passed (1=ok, 0=fail).",
            "# TYPE cv_db_healthy gauge",
            f"cv_db_healthy {db_ok}",
            "# HELP cv_log_writer_alive Whether background LogHub writer thread is alive (1=ok, 0=dead).",
            "# TYPE cv_log_writer_alive gauge",
            f"cv_log_writer_alive {writer_ok}",
            "# HELP cv_log_hub_dropped_total Total log/event records dropped due to full queue.",
            "# TYPE cv_log_hub_dropped_total counter",
            f"cv_log_hub_dropped_total {dropped_logs}",
            "# HELP cv_log_hub_event_dropped_total Total alert events dropped due to full event queue.",
            "# TYPE cv_log_hub_event_dropped_total counter",
            f"cv_log_hub_event_dropped_total {dropped_events}",
            "# HELP cv_streams_configured Total configured camera streams.",
            "# TYPE cv_streams_configured gauge",
            f"cv_streams_configured {streams_total}",
            "# HELP cv_streams_running Currently running camera stream pipelines.",
            "# TYPE cv_streams_running gauge",
            f"cv_streams_running {streams_running}",
        ]

        processed_samples: list[str] = []
        algo_error_samples: list[str] = []
        avg_algo_ms_samples: list[str] = []
        ingest_dropped_samples: list[str] = []

        for item in streams:
            sid = str(item.get("stream_id", "")).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
            pipeline = manager.get_pipeline(str(item.get("stream_id", ""))) if manager is not None else None
            if pipeline is not None:
                pm = pipeline.get_metrics()
                processed = int(pm.get("processed_frames", 0))
                algo_errors = int(pm.get("algo_errors", 0))
                avg_algo_ms = float(pm.get("avg_algo_ms", 0.0))
                ingest_dropped = int((pm.get("ingest") or {}).get("dropped_frames", 0))
            else:
                processed = int(item.get("processed_frames", 0))
                algo_errors = 0
                avg_algo_ms = float(item.get("avg_algo_ms", 0.0))
                ingest_dropped = 0
            processed_samples.append(f'cv_stream_processed_frames_total{{stream_id="{sid}"}} {processed}')
            algo_error_samples.append(f'cv_stream_algo_errors_total{{stream_id="{sid}"}} {algo_errors}')
            avg_algo_ms_samples.append(f'cv_stream_avg_algo_ms{{stream_id="{sid}"}} {avg_algo_ms:.2f}')
            ingest_dropped_samples.append(
                f'cv_stream_ingest_dropped_frames_total{{stream_id="{sid}"}} {ingest_dropped}'
            )

        lines.extend(
            [
                "# HELP cv_stream_processed_frames_total Processed frames per stream.",
                "# TYPE cv_stream_processed_frames_total counter",
                *processed_samples,
                "# HELP cv_stream_algo_errors_total Algorithm inference errors per stream.",
                "# TYPE cv_stream_algo_errors_total counter",
                *algo_error_samples,
                "# HELP cv_stream_avg_algo_ms Exponential moving average algorithm latency in ms.",
                "# TYPE cv_stream_avg_algo_ms gauge",
                *avg_algo_ms_samples,
                "# HELP cv_stream_ingest_dropped_frames_total Ingest dropped frames per stream.",
                "# TYPE cv_stream_ingest_dropped_frames_total counter",
                *ingest_dropped_samples,
            ]
        )

        return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8")

    return app


def run() -> None:
    parser = argparse.ArgumentParser(description="Start the cv-stream-base backend video streaming service")
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to settings.yaml (defaults to backend/config/settings.yaml)",
    )
    args = parser.parse_args()
    settings = load_settings(args.config)
    app = create_app(settings)
    uvicorn.run(app, host=settings.server.host, port=settings.server.port)


if __name__ == "__main__":
    run()
