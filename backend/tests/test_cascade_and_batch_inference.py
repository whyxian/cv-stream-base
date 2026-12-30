from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from cv_stream_base.config import (
    InferenceServiceConfig,
    LoggingConfig,
    MediaMtxConfig,
    MultiStreamRuleConfig,
    StreamItemConfig,
)
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection
from cv_stream_base.core.pipeline.runner import StreamPipeline
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.demos import (
    DEMO_INFERENCE_SPECS,
    DEMO_MULTI_RULE_SPECS,
    DEMO_SINGLE_RULE_SPECS,
    PackTemporalVlmVerifyRule,
    VlmAnomalyVerifyDetector,
)
from cv_stream_base.inference import (
    AsyncInferenceDispatcher,
    InferenceServiceRegistry,
    SecondaryInferenceRequest,
)
from cv_stream_base.rules import FrameInferenceSnapshot, RuleCoordinator


class _SingleOnlyClient:
    def __init__(self, _params: dict[str, Any] | None = None) -> None:
        self.seen_frame_ids: list[int] = []

    def process(self, packet: FramePacket) -> AlgoResult:
        self.seen_frame_ids.append(packet.frame_id)
        return AlgoResult(extra={"mode": "single_fallback", "frame_id": packet.frame_id})

    def close(self) -> None:
        return None


def _make_packet(stream_id: str, frame_id: int, val: int = 10) -> FramePacket:
    return FramePacket(
        stream_id=stream_id,
        frame_id=frame_id,
        image=np.full((8, 8, 3), val, dtype=np.uint8),
        capture_ts=1000.0 + frame_id,
        extra={"capture_mono_ts": 10.0 + frame_id},
    )


def test_registry_infer_and_proxy_process_batch_with_fallback() -> None:
    """验证 BatchInferenceClient.process_batch() 优先调用，普通单帧客户端自动回退最后一帧。"""
    registry = InferenceServiceRegistry(
        driver_factories={
            "batch_verify": lambda params: VlmAnomalyVerifyDetector(params),
            "single_only": lambda params: _SingleOnlyClient(params),
        },
        driver_specs={"batch_verify": DEMO_INFERENCE_SPECS["vlm_anomaly_verify"]},
    )
    registry.configure(
        [
            InferenceServiceConfig(
                service_id="svc_batch",
                name="Batch Verifier",
                driver="batch_verify",
                params={"min_batch_size": 2},
            ),
            InferenceServiceConfig(
                service_id="svc_single",
                name="Single Only",
                driver="single_only",
                params={},
            ),
        ]
    )
    try:
        packets = [_make_packet("cam_01", 1), _make_packet("cam_02", 2)]
        proxy_batch = registry.get_proxy("svc_batch")
        res = proxy_batch.process_batch(packets)
        assert res.extra["verified"] is True
        assert res.extra["batch_size"] == 2
        assert res.extra["stream_ids"] == ["cam_01", "cam_02"]

        fallback_res = registry.infer("svc_single", packets)
        assert fallback_res.extra["frame_id"] == 2
        assert fallback_res.extra["mode"] == "single_fallback"
    finally:
        registry.close()


def test_async_dispatcher_dedup_backpressure_and_error_isolation() -> None:
    """验证异步派发器非阻塞执行、dedup_key 在途去重、max_pending 丢弃计数与异常隔离。"""
    gate = threading.Event()
    started = threading.Event()

    class _SlowClient:
        def process(self, packet: FramePacket) -> AlgoResult:
            started.set()
            gate.wait(timeout=2.0)
            return AlgoResult(extra={"frame_id": packet.frame_id})

        def close(self) -> None:
            return None

    class _BoomClient:
        def process(self, packet: FramePacket) -> AlgoResult:
            _ = packet
            raise RuntimeError("stage2 boom")

        def close(self) -> None:
            return None

    registry = InferenceServiceRegistry(
        driver_factories={
            "slow": lambda _p: _SlowClient(),
            "boom": lambda _p: _BoomClient(),
        }
    )
    registry.configure(
        [
            InferenceServiceConfig(service_id="svc_slow", name="Slow", driver="slow"),
            InferenceServiceConfig(service_id="svc_boom", name="Boom", driver="boom"),
        ]
    )
    dispatcher = AsyncInferenceDispatcher(registry, max_workers=1, max_pending=2)
    errors: list[str] = []
    alerts_seen: list[AlgoAlert] = []
    try:
        pkt = _make_packet("cam_01", 1)
        assert dispatcher.submit(
            SecondaryInferenceRequest(
                service_id="svc_slow",
                packets=[pkt],
                on_result=lambda _r: [AlgoAlert(message="ok", level="INFO")],
                on_alerts=alerts_seen.extend,
                dedup_key="k1",
            )
        )
        assert started.wait(timeout=1.0)
        # 同 dedup_key 在途应被去重丢弃
        assert not dispatcher.submit(
            SecondaryInferenceRequest(
                service_id="svc_slow",
                packets=[pkt],
                on_result=lambda _r: None,
                on_alerts=alerts_seen.extend,
                dedup_key="k1",
            )
        )
        # 第 2 个在途任务填满 max_pending=2
        assert dispatcher.submit(
            SecondaryInferenceRequest(
                service_id="svc_boom",
                packets=[pkt],
                on_result=lambda _r: None,
                on_alerts=alerts_seen.extend,
                on_error=lambda exc: errors.append(str(exc)),
                dedup_key="k2",
            )
        )
        # 第 3 个超上限被背压丢弃
        assert not dispatcher.submit(
            SecondaryInferenceRequest(
                service_id="svc_boom",
                packets=[pkt],
                on_result=lambda _r: None,
                on_alerts=alerts_seen.extend,
                dedup_key="k3",
            )
        )
        gate.set()
        dispatcher.close(wait=True)

        stats = dispatcher.get_stats()
        assert stats["submitted"] == 2
        assert stats["dropped"] == 2
        assert stats["completed"] == 1
        assert stats["failed"] == 1
        assert errors == ["stage2 boom"]
        assert len(alerts_seen) == 1 and alerts_seen[0].message == "ok"
    finally:
        gate.set()
        dispatcher.close(wait=True)
        registry.close()


def test_pipeline_temporal_cascade_rule_end_to_end(tmp_path: Path) -> None:
    """端到端验证单流规则缓存 3 帧后异步提交二阶段复核并产出告警/语音/统计事件。"""
    db = AppDatabase(tmp_path / "cascade.db")
    log_hub = LogHub(LoggingConfig(root_dir=str(tmp_path / "logs")), db=db)

    class _Stage1Detector:
        def process(self, packet: FramePacket) -> AlgoResult:
            _ = packet
            return AlgoResult(
                detections=[Detection(label="person", score=0.88, bbox=(10, 10, 100, 100))],
            )

        def close(self) -> None:
            return None

    registry = InferenceServiceRegistry(
        driver_factories={
            "stage1": lambda _p: _Stage1Detector(),
            "vlm_anomaly_verify": lambda p: VlmAnomalyVerifyDetector(p),
        },
        driver_specs={"vlm_anomaly_verify": DEMO_INFERENCE_SPECS["vlm_anomaly_verify"]},
    )
    registry.configure(
        [
            InferenceServiceConfig(service_id="svc_stage1", name="Stage 1", driver="stage1"),
            InferenceServiceConfig(
                service_id="svc_vlm_anomaly_verify",
                name="Stage 2 Verify",
                driver="vlm_anomaly_verify",
                params={"min_batch_size": 3},
            ),
        ]
    )
    dispatcher = AsyncInferenceDispatcher(registry, max_workers=2, max_pending=8, log_hub=log_hub)
    rule = PackTemporalVlmVerifyRule(
        {"verify_service_id": "svc_vlm_anomaly_verify", "window_frames": 3, "cooldown_sec": 0.0}
    )
    pipeline = StreamPipeline(
        StreamItemConfig(
            stream_id="cam_cascade",
            name="Cascade Cam",
            rtsp_url="rtsp://127.0.0.1:8554/live/cascade",
            publish_enabled=False,
            inference_service_id="svc_stage1",
        ),
        inference_client=registry.get_proxy("svc_stage1"),
        mediamtx=MediaMtxConfig(),
        ffmpeg_bin="ffmpeg",
        log_hub=log_hub,
        rules=[rule],
        rule_names=["pack_temporal_vlm_verify"],
        inference_dispatcher=dispatcher,
        db=db,
    )
    try:
        for fid in (1, 2, 3):
            pkt = _make_packet("cam_cascade", fid, val=fid * 10)
            assert pipeline._process_packet(pkt, pipeline._run_generation, pipeline._stop_event)
        # 等待后台二次复核完成并入库
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and dispatcher.get_stats()["completed"] < 1:
            time.sleep(0.02)
        dispatcher.close(wait=True)
        log_hub.flush()

        logs = log_hub.get_recent_biz_logs(stream_id="cam_cascade", limit=20)
        assert any(
            e.rule_id == "pack_temporal_vlm_verify"
            and e.rule_scope == "single"
            and e.message_key == "log.biz.pack_temporal_vlm_confirmed"
            and e.voice is not None
            for e in logs
        )
        events = db.query_events(stream_id="cam_cascade", limit=10)
        assert any(ev["outcome"] == "non_compliant" for ev in events)
    finally:
        dispatcher.close(wait=True)
        registry.close()
        log_hub.close()
        db.close()


def test_coordinator_multiview_requires_frame_and_strips_when_unused(tmp_path: Path) -> None:
    """验证 requires_frame=True 跨流规则保留同步帧并异步批量复核，普通规则自动剥离 frame=None。"""
    db = AppDatabase(tmp_path / "mv.db")
    log_hub = LogHub(LoggingConfig(root_dir=str(tmp_path / "logs")), db=db)

    seen_batches: list[list[str]] = []

    class _RecorderVerify:
        def process(self, packet: FramePacket) -> AlgoResult:
            return self.process_batch([packet])

        def process_batch(self, packets: Sequence[FramePacket]) -> AlgoResult:
            seen_batches.append([p.stream_id for p in packets])
            return AlgoResult(
                extra={"verified": True, "batch_size": len(packets), "stream_ids": [p.stream_id for p in packets]},
            )

        def close(self) -> None:
            return None

    registry = InferenceServiceRegistry(driver_factories={"rec_verify": lambda _p: _RecorderVerify()})
    registry.configure(
        [InferenceServiceConfig(service_id="svc_vlm_anomaly_verify", name="Verify", driver="rec_verify")]
    )
    dispatcher = AsyncInferenceDispatcher(registry, max_workers=2, max_pending=8, log_hub=log_hub)
    coordinator = RuleCoordinator(
        multi_rule_specs=DEMO_MULTI_RULE_SPECS,
        log_hub=log_hub,
        db=db,
        inference_dispatcher=dispatcher,
    )
    assert "pack_temporal_vlm_verify" in DEMO_SINGLE_RULE_SPECS
    try:
        # 1) 普通规则未声明 requires_frame -> 缓存时必须剥离 frame=None
        coordinator.configure(
            [
                MultiStreamRuleConfig(
                    rule_id="relay_no_frame",
                    name="Relay",
                    rule="pack_line_relay_fsm",
                    stream_ids=["cam_01", "cam_02"],
                    enabled=True,
                )
            ]
        )
        coordinator.publish(
            FrameInferenceSnapshot(
                stream_id="cam_01",
                stream_name="CAM 01",
                frame_id=1,
                mono_ts=10.0,
                wall_ts=1000.0,
                result=AlgoResult(),
                frame=np.zeros((4, 4, 3), dtype=np.uint8),
            )
        )
        assert coordinator._latest["cam_01"].frame is None

        # 2) requires_frame=True 的多视角复核规则 -> 保留同步帧并触发批量二次推理
        coordinator.configure(
            [
                MultiStreamRuleConfig(
                    rule_id="mv_verify",
                    name="Multi-View Verify",
                    rule="pack_dual_view_vlm_verify",
                    stream_ids=["cam_01", "cam_02"],
                    enabled=True,
                    params={"verify_service_id": "svc_vlm_anomaly_verify", "sync_window_sec": 3.0, "cooldown_sec": 0.0},
                )
            ]
        )
        det = [Detection(label="person", score=0.9, bbox=(10, 10, 100, 100))]
        coordinator.publish(
            FrameInferenceSnapshot(
                stream_id="cam_01",
                stream_name="CAM 01",
                frame_id=10,
                mono_ts=20.0,
                wall_ts=2000.0,
                result=AlgoResult(detections=det),
                frame=np.full((4, 4, 3), 1, dtype=np.uint8),
            )
        )
        coordinator.publish(
            FrameInferenceSnapshot(
                stream_id="cam_02",
                stream_name="CAM 02",
                frame_id=11,
                mono_ts=20.5,
                wall_ts=2000.5,
                result=AlgoResult(detections=det),
                frame=np.full((4, 4, 3), 2, dtype=np.uint8),
            )
        )
        assert coordinator._latest["cam_01"].frame is not None
        assert coordinator._latest["cam_02"].frame is not None

        dispatcher.close(wait=True)
        log_hub.flush()
        assert seen_batches == [["cam_01", "cam_02"]]
        logs = log_hub.get_recent_biz_logs(limit=20)
        assert any(
            e.rule_id == "mv_verify"
            and e.rule_scope == "multi"
            and e.related_stream_ids == ["cam_01", "cam_02"]
            and e.message_key == "log.biz.pack_dual_vlm_confirmed"
            for e in logs
        )
    finally:
        dispatcher.close(wait=True)
        registry.close()
        log_hub.close()
        db.close()
