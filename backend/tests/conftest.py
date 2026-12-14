from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cv_stream_base.config import (
    AiLogConfig,
    AppSettings,
    BizLogConfig,
    DevLogConfig,
    InferenceServiceConfig,
    LoggingConfig,
    ServerConfig,
    StorageConfig,
    StreamItemConfig,
)
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.main import create_app
from cv_stream_base.rules.models import FrameInferenceSnapshot


def make_logging_config(tmp_path: Path, *, subdir: str = "logs", **kw: Any) -> LoggingConfig:
    return LoggingConfig(
        root_dir=str(tmp_path / subdir),
        biz=BizLogConfig(
            retention_days=kw.get("retention_days", 15),
            dedup_window_sec=kw.get("dedup_window_sec", 0.0),
            write_jsonl=kw.get("write_jsonl", True),
            write_sqlite=kw.get("write_sqlite", False),
        ),
        dev=DevLogConfig(
            level=kw.get("dev_level", "INFO"),
            enable_app_log=kw.get("enable_app_log", True),
            enable_error_log=kw.get("enable_error_log", True),
            enable_module_logs=kw.get("enable_module_logs", True),
            retention_days=kw.get("dev_retention_days", 15),
            console_enabled=False,
        ),
        ai=AiLogConfig(
            enable_incidents=kw.get("enable_incidents", False),
            incident_min_level=kw.get("incident_min_level", "ERROR"),
            incident_cooldown_sec=kw.get("incident_cooldown_sec", 0.0),
        ),
    )


def make_settings(tmp_path: Path, *, api_token: str = "", db_name: str = "test.db", **kw: Any) -> AppSettings:
    log_kw = {k: kw.pop(k) for k in ("write_sqlite", "dedup_window_sec") if k in kw}
    return AppSettings(
        server=ServerConfig(cors_origins=kw.pop("cors_origins", ["*"]), api_token=api_token),
        storage=StorageConfig(db_path=str(tmp_path / db_name)),
        logging=make_logging_config(tmp_path, **log_kw),
        streams=kw.pop("streams", []),
        **kw,
    )


def make_app(tmp_path: Path, *, api_token: str = "", auto_start_streams: bool = False, **kw: Any) -> FastAPI:
    return create_app(make_settings(tmp_path, api_token=api_token, **kw), auto_start_streams=auto_start_streams)


def make_frame_packet(
    stream_id: str = "cam_01",
    frame_id: int = 1,
    *,
    width: int = 64,
    height: int = 64,
    channels: int = 3,
    dtype: Any = np.uint8,
    **kw: Any,
) -> FramePacket:
    shape = (height, width) if channels == 0 else (height, width, channels)
    kw.setdefault("capture_ts", 1.0)
    kw.setdefault("src_fps", 10.0)
    kw.setdefault("original_size", (width, height))
    return FramePacket(image=np.zeros(shape, dtype=dtype), stream_id=stream_id, frame_id=frame_id, **kw)


def make_snapshot(
    stream_id: str = "cam_01",
    stream_name: str = "1号工位",
    *,
    frame_id: int = 1,
    mono_ts: float = 10.0,
    wall_ts: float | None = None,
    **kw: Any,
) -> FrameInferenceSnapshot:
    result = kw.get("result")
    if result is None:
        dets = kw.get("detections")
        label, is_alert = kw.get("label"), kw.get("is_alert", False)
        if dets is None:
            dets = (
                [
                    Detection(
                        bbox=(10, 10, 100, 100),
                        label=label or "person",
                        state=kw.get("state", ""),
                        display_label=kw.get("display_label") or ("人员" if label is None else ""),
                        display_state=kw.get("display_state", ""),
                        score=0.95,
                        is_alert=is_alert,
                    )
                ]
                if (label is not None or is_alert)
                else []
            )
        extra = {"has_defect": kw.get("has_defect", False), "has_alert": is_alert, **(kw.get("extra") or {})}
        result = AlgoResult(detections=dets, rendered_image=kw.get("rendered_image"), extra=extra)
    return FrameInferenceSnapshot(
        stream_id=stream_id,
        stream_name=stream_name,
        frame_id=frame_id,
        mono_ts=mono_ts,
        wall_ts=1000.0 + mono_ts if wall_ts is None else wall_ts,
        result=result,
    )


def make_stream_cfg(stream_id: str = "cam_01", **kw: Any) -> StreamItemConfig:
    kw.setdefault("name", f"Camera {stream_id}")
    kw.setdefault("rtsp_url", f"rtsp://127.0.0.1:8554/live/{stream_id}")
    kw.setdefault("inference_service_id", "svc_mock_json")
    kw.setdefault("publish_enabled", False)
    return StreamItemConfig(stream_id=stream_id, **kw)


def make_service_cfg(service_id: str = "svc_1", **kw: Any) -> InferenceServiceConfig:
    kw.setdefault("name", service_id)
    kw.setdefault("driver", "mock_json")
    return InferenceServiceConfig(service_id=service_id, **kw)


class DummyInferenceClient:
    def __init__(self, params: dict[str, Any] | None = None, *, result: AlgoResult | None = None) -> None:
        self.params = params or {}
        if self.params.get("fail"):
            raise RuntimeError("driver init boom")
        self._result = result or AlgoResult()
        self.close_calls = 0

    def process(self, packet: FramePacket) -> AlgoResult:
        return self._result

    def close(self) -> None:
        self.close_calls += 1


class FakeStreamResponse:
    def __init__(
        self, chunks: list[bytes], *, headers: dict[str, str] | None = None, on_enter: Callable[[], None] | None = None
    ) -> None:
        self._chunks, self.headers, self._on_enter = chunks, headers or {}, on_enter

    def __enter__(self) -> FakeStreamResponse:
        if self._on_enter is not None:
            self._on_enter()
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self) -> Iterator[bytes]:
        yield from self._chunks


class FakePipelineManager:
    def __init__(self, streams: list[dict[str, Any]]) -> None:
        self._streams = streams

    def list_streams(self) -> list[dict[str, Any]]:
        return self._streams

    def get_pipeline(self, stream_id: str) -> None:
        return None


class FailingRule:
    def __init__(self, msg: str = "boom") -> None:
        self._msg = msg

    def evaluate(self, *_args: Any, **_kwargs: Any) -> list[AlgoAlert]:
        raise RuntimeError(self._msg)

    def reset(self) -> None:
        return None


@pytest.fixture
def make_db(tmp_path: Path) -> Iterator[Callable[..., AppDatabase]]:
    dbs: list[AppDatabase] = []

    def _factory(name: str = "test.db") -> AppDatabase:
        db = AppDatabase(tmp_path / name)
        dbs.append(db)
        return db

    yield _factory
    for db in reversed(dbs):
        db.close()


@pytest.fixture
def make_hub(tmp_path: Path) -> Iterator[Callable[..., LogHub]]:
    hubs: list[LogHub] = []

    def _factory(*, db: AppDatabase | None = None, **cfg_kwargs: Any) -> LogHub:
        cfg_kwargs.setdefault("write_sqlite", db is not None)
        hub = LogHub(make_logging_config(tmp_path, **cfg_kwargs), db=db)
        hubs.append(hub)
        return hub

    yield _factory
    for hub in reversed(hubs):
        hub.close()


@pytest.fixture
def make_client(tmp_path: Path) -> Iterator[Callable[..., TestClient]]:
    with ExitStack() as stack:

        def _factory(*, api_token: str = "", subdir: str = "", **settings_kwargs: Any) -> TestClient:
            root = tmp_path / subdir if subdir else tmp_path
            if subdir:
                root.mkdir(parents=True, exist_ok=True)
            return stack.enter_context(TestClient(make_app(root, api_token=api_token, **settings_kwargs)))

        yield _factory
