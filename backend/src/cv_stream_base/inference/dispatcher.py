from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult

if TYPE_CHECKING:
    from cv_stream_base.core.logging import LogHub
    from cv_stream_base.inference.registry import InferenceServiceRegistry


@dataclass(slots=True)
class SecondaryInferenceRequest:
    """规则引擎发起的异步二次推理任务（支持单帧 ROI、单路多帧时序、多路同步帧联合复核）。"""

    service_id: str
    packets: list[FramePacket]
    on_result: Callable[[AlgoResult], list[AlgoAlert] | None]
    on_alerts: Callable[[list[AlgoAlert]], None]
    on_error: Callable[[Exception], None] | None = None
    dedup_key: str | None = None


class AsyncInferenceDispatcher:
    """
    有界异步二次推理派发器：
    1) 绝不阻塞高速 StreamPipeline 主抽帧/推流线程（例如 VLM / OCR / 细粒度复核耗时 1~5s）；
    2) 复用 InferenceServiceRegistry 的共享连接池、熔断器、热切换与 DISPLAY_MAP；
    3) 支持 max_pending 背压丢弃与 dedup_key 在途去重，防止高频疑似帧打爆后台算力节点。
    """

    def __init__(
        self,
        registry: InferenceServiceRegistry,
        *,
        max_workers: int = 4,
        max_pending: int = 32,
        log_hub: LogHub | None = None,
    ) -> None:
        self._registry = registry
        self._max_pending = max(1, int(max_pending))
        self._log = log_hub.get_logger("inference_dispatcher") if log_hub is not None else None
        self._executor = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="cv-secondary")
        self._lock = threading.Lock()
        self._closed = False
        self._pending = 0
        self._in_flight_keys: set[str] = set()
        self._submitted = 0
        self._completed = 0
        self._failed = 0
        self._dropped = 0

    def submit(self, request: SecondaryInferenceRequest) -> bool:
        """非阻塞提交二次推理任务；若已关闭、队列已满或同 dedup_key 在途则返回 False。"""
        if not request.packets:
            return False
        with self._lock:
            if self._closed or self._pending >= self._max_pending:
                self._dropped += 1
                return False
            if request.dedup_key and request.dedup_key in self._in_flight_keys:
                self._dropped += 1
                return False
            self._pending += 1
            self._submitted += 1
            if request.dedup_key:
                self._in_flight_keys.add(request.dedup_key)

        try:
            self._executor.submit(self._execute, request)
        except Exception:
            with self._lock:
                self._pending = max(0, self._pending - 1)
                self._dropped += 1
                if request.dedup_key:
                    self._in_flight_keys.discard(request.dedup_key)
            return False
        return True

    def _execute(self, request: SecondaryInferenceRequest) -> None:
        succeeded = False
        try:
            result = self._registry.infer(request.service_id, request.packets)
            alerts = request.on_result(result)
            if alerts:
                request.on_alerts(alerts)
            succeeded = True
        except Exception as exc:
            if request.on_error is not None:
                try:
                    request.on_error(exc)
                except Exception as cb_exc:
                    if self._log is not None:
                        self._log.dev_error("Secondary inference on_error callback failed", exc=cb_exc)
            elif self._log is not None:
                self._log.dev_error(
                    f"Secondary inference failed for service '{request.service_id}'",
                    exc=exc,
                    service_id=request.service_id,
                    dedup_key=request.dedup_key,
                )
        finally:
            with self._lock:
                self._pending = max(0, self._pending - 1)
                if request.dedup_key:
                    self._in_flight_keys.discard(request.dedup_key)
                if succeeded:
                    self._completed += 1
                else:
                    self._failed += 1

    def get_stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "pending": self._pending,
                "submitted": self._submitted,
                "completed": self._completed,
                "failed": self._failed,
                "dropped": self._dropped,
            }

    def close(self, *, wait: bool = True) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._executor.shutdown(wait=wait)


__all__ = [
    "AsyncInferenceDispatcher",
    "SecondaryInferenceRequest",
]
