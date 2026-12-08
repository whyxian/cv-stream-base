from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from cv_stream_base import __version__
from cv_stream_base.api import logs_router, streams_router
from cv_stream_base.config import AppSettings, InferenceServiceConfig, load_settings
from cv_stream_base.core.i18n import set_default_locale
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline import InferenceFactory, PipelineManager
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.inference import (
    BUILTIN_INFERENCE_CLIENTS,
    BUILTIN_INFERENCE_SPECS,
    InferenceServiceRegistry,
)
from cv_stream_base.rules import (
    BUILTIN_MULTI_RULE_SPECS,
    BUILTIN_SINGLE_RULE_SPECS,
    RuleCoordinator,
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


def create_app(
    settings: AppSettings | None = None,
    *,
    extra_inferences: dict[str, InferenceFactory] | None = None,
    auto_start_streams: bool = True,
) -> FastAPI:
    cfg = settings or load_settings()
    set_default_locale(cfg.locale)
    inferences = {**BUILTIN_INFERENCE_CLIENTS, **(extra_inferences or {})}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # 1) 按依赖顺序初始化核心组件：SQLite -> LogHub -> InferenceServiceRegistry -> RuleCoordinator -> PipelineManager
        db = AppDatabase(cfg.storage.db_path)
        log_hub = LogHub(cfg.logging, db=db)
        sys_log = log_hub.get_logger("api_server")

        service_registry = InferenceServiceRegistry(
            driver_factories=inferences,
            driver_specs=BUILTIN_INFERENCE_SPECS,
        )
        db.seed_inference_services_if_empty(
            cfg.inference_services or _builtin_default_services()
        )
        service_registry.configure(db.list_inference_services())

        coordinator = RuleCoordinator(
            multi_rule_specs=BUILTIN_MULTI_RULE_SPECS,
            log_hub=log_hub,
            db=db,
        )
        db.seed_multi_rules_if_empty(cfg.multi_stream_rules)
        coordinator.configure(db.list_multi_rules())
        manager = PipelineManager(
            cfg,
            log_hub,
            service_registry,
            db=db,
            inference_specs=BUILTIN_INFERENCE_SPECS,
            single_rule_specs=BUILTIN_SINGLE_RULE_SPECS,
            multi_rule_specs=BUILTIN_MULTI_RULE_SPECS,
            rule_coordinator=coordinator,
        )

        app.state.settings = cfg
        app.state.db = db
        app.state.log_hub = log_hub
        app.state.service_registry = service_registry
        app.state.rule_coordinator = coordinator
        app.state.pipeline_manager = manager

        # 2) 按需自动拉起已启用的视频流管线（单测场景可通过 auto_start_streams=False 关闭）
        sys_log.biz_info(
            message_key="log.biz.system_started",
            message_params={"app_name": cfg.app_name},
        )
        if auto_start_streams:
            manager.start_all()

        try:
            yield
        finally:
            # 3) 按逆序优雅停机：先停视频管线，再释放共享推理连接池，最后刷盘关闭日志与数据库
            sys_log.biz_info(
                message_key="log.biz.system_stopping",
                message_params={"app_name": cfg.app_name},
            )
            manager.stop_all()
            service_registry.close()
            log_hub.flush()
            log_hub.close()
            db.close()

    app = FastAPI(
        title=cfg.app_name,
        version=__version__,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.server.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(streams_router)
    app.include_router(logs_router)

    @app.get("/api/health", tags=["system"])
    def health() -> dict[str, Any]:
        return {"status": "ok", "app": cfg.app_name, "version": __version__}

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
