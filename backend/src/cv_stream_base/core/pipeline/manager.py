from __future__ import annotations

from collections.abc import Callable
from typing import Any

from cv_stream_base.config import AppSettings, StreamItemConfig
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.pipeline.models import AlgorithmAdapter
from cv_stream_base.core.pipeline.runner import StreamPipeline

AdapterFactory = Callable[[dict[str, Any]], AlgorithmAdapter]


class PipelineManager:
    """所有摄像头处理管线的统一注册表与生命周期管理器。"""

    def __init__(
        self,
        settings: AppSettings,
        log_hub: LogHub,
        adapter_factories: dict[str, AdapterFactory],
    ) -> None:
        self._settings = settings
        self._log_hub = log_hub
        self._log = log_hub.get_logger("pipeline_manager")
        self._adapter_factories = dict(adapter_factories)
        self._pipelines: dict[str, StreamPipeline] = {}

    def start_all(self) -> None:
        for item in self._settings.streams:
            if not item.enabled:
                self._log.dev_info("Skipping disabled stream", stream_id=item.stream_id)
                continue
            self.add_and_start(item)

    def add_and_start(self, item: StreamItemConfig) -> StreamPipeline:
        if item.stream_id in self._pipelines:
            self.stop_stream(item.stream_id)

        factory = self._adapter_factories.get(item.adapter)
        if factory is None:
            msg = f"Unknown algorithm adapter: {item.adapter}"
            self._log.biz_error(
                f"{item.name} 启动失败：未找到算法适配器 {item.adapter}",
                code=ErrorCode.PIPE_INIT_ERROR,
                dev_msg=msg,
                context={"stream_id": item.stream_id, "adapter": item.adapter},
            )
            raise KeyError(msg)

        adapter = factory(item.adapter_params)
        pipeline = StreamPipeline(
            item,
            adapter=adapter,
            mediamtx=self._settings.mediamtx,
            ffmpeg_bin=self._settings.ffmpeg_bin,
            log_hub=self._log_hub,
            heartbeat_interval_sec=self._settings.logging.biz.heartbeat_interval_sec,
        )
        self._pipelines[item.stream_id] = pipeline
        pipeline.start()
        return pipeline

    def stop_stream(self, stream_id: str) -> bool:
        pipeline = self._pipelines.get(stream_id)
        if pipeline is None:
            return False
        pipeline.stop()
        return True

    def restart_stream(self, stream_id: str) -> bool:
        pipeline = self._pipelines.get(stream_id)
        if pipeline is None:
            return False
        cfg = pipeline.config
        self.add_and_start(cfg)
        return True

    def stop_all(self) -> None:
        for stream_id in list(self._pipelines.keys()):
            self.stop_stream(stream_id)

    def get_pipeline(self, stream_id: str) -> StreamPipeline | None:
        return self._pipelines.get(stream_id)

    def list_streams(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for pipeline in self._pipelines.values():
            metrics = pipeline.get_metrics()
            ingest_state = metrics["ingest"]["state"]
            items.append(
                {
                    "stream_id": pipeline.stream_id,
                    "name": pipeline.name,
                    "adapter": pipeline.config.adapter,
                    "state": ingest_state,
                    "running": pipeline.is_running(),
                    "target_fps": pipeline.config.target_fps,
                    "src_fps": metrics["ingest"]["src_fps"],
                    "out_fps": metrics["ingest"]["out_fps"],
                    "avg_algo_ms": metrics["avg_algo_ms"],
                    "processed_frames": metrics["processed_frames"],
                    "play_urls": pipeline.get_play_urls(),
                }
            )
        return items
