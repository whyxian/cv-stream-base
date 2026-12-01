from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from cv_stream_base import __version__
from cv_stream_base.adapters import BUILTIN_ADAPTER_SPECS, BUILTIN_ADAPTERS
from cv_stream_base.api import logs_router, streams_router
from cv_stream_base.config import AppSettings, load_settings
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline import AdapterFactory, PipelineManager
from cv_stream_base.core.storage import AppDatabase


def create_app(
    settings: AppSettings | None = None,
    *,
    extra_adapters: dict[str, AdapterFactory] | None = None,
    auto_start_streams: bool = True,
) -> FastAPI:
    cfg = settings or load_settings()
    adapters = {**BUILTIN_ADAPTERS, **(extra_adapters or {})}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = AppDatabase(cfg.storage.db_path)
        log_hub = LogHub(cfg.logging, db=db)
        sys_log = log_hub.get_logger("api_server")
        manager = PipelineManager(
            cfg,
            log_hub,
            adapters,
            db=db,
            adapter_specs=BUILTIN_ADAPTER_SPECS,
        )

        app.state.settings = cfg
        app.state.db = db
        app.state.log_hub = log_hub
        app.state.pipeline_manager = manager

        sys_log.biz_info(f"{cfg.app_name} 服务启动完成")
        if auto_start_streams:
            manager.start_all()

        try:
            yield
        finally:
            sys_log.biz_info(f"{cfg.app_name} 服务正在停止...")
            manager.stop_all()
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
    parser = argparse.ArgumentParser(description="启动 cv-stream-base 后端视频流服务")
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="settings.yaml 配置文件路径（默认读取 backend/config/settings.yaml）",
    )
    args = parser.parse_args()
    settings = load_settings(args.config)
    app = create_app(settings)
    uvicorn.run(app, host=settings.server.host, port=settings.server.port)


if __name__ == "__main__":
    run()
