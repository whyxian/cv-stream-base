from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import cv2
import httpx
import numpy as np
import pytest
from conftest import make_frame_packet, make_logging_config, make_stream_cfg
from fastapi.testclient import TestClient

from cv_stream_base.api import ApiCode
from cv_stream_base.api.responses import _status_to_api_code
from cv_stream_base.config import AppSettings, InferenceServiceConfig
from cv_stream_base.core.ingest import RtspStream
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.pipeline.manager import PipelineManager
from cv_stream_base.core.pipeline.models import AlgoResult
from cv_stream_base.core.publish.video_publisher import VideoPublisher, _write_all
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.inference import InferenceServiceRegistry
from cv_stream_base.inference.http_client import HttpInferenceClient
from cv_stream_base.inference.registry import _mask_service_dump, _restore_masked_headers
from cv_stream_base.rules import BUILTIN_MULTI_RULE_SPECS, RuleCoordinator, RuleStateHub
from cv_stream_base.rules.builtin_single import ActionSequenceParams, DefectFlagRule
from cv_stream_base.rules.models import FrameInferenceSnapshot
from cv_stream_base.rules.state_machine import RuleStateSnapshot


def test_http_client_half_open_recovers_on_imencode_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug 1.3: 半开探测期间 cv2.imencode 异常必须释放 _cb_half_open_probing 避免永久死锁。"""
    client = HttpInferenceClient(
        {
            "endpoint": "http://127.0.0.1:9000/infer",
            "circuit_breaker_threshold": 1,
            "circuit_breaker_cooldown_sec": 0.5,
        }
    )
    try:
        client._record_failure()
        client._cb_open_until = time.monotonic() - 0.1
        pkt = make_frame_packet("cam_01", width=16, height=16)

        monkeypatch.setattr(cv2, "imencode", lambda *_a, **_kw: (False, np.array([])))
        with pytest.raises(RuntimeError, match="Failed to encode"):
            client.process(pkt)
        assert client._cb_half_open_probing is False
        assert client._cb_open_until > time.monotonic()
    finally:
        client.close()


def test_http_image_parses_metadata_headers_for_defect_rule() -> None:
    """Bug 1.2: http_image 模式解析 X-CV-Has-Defect / X-CV-Extra / X-CV-Alerts 触发规则告警。"""
    ok, encoded = cv2.imencode(".png", np.zeros((16, 16, 3), dtype=np.uint8))
    assert ok
    img_bytes = encoded.tobytes()

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=img_bytes,
            headers={
                "Content-Type": "image/png",
                "X-CV-Has-Defect": "true",
                "X-CV-Has-Alert": "1",
                "X-CV-Extra": json.dumps({"defect_box": [1, 2, 10, 12]}),
                "X-CV-Alerts": json.dumps([{"level": "WARNING", "message": "crack detected"}]),
            },
        )

    client = HttpInferenceClient({"endpoint": "http://127.0.0.1:9000/render"}, response_mode="image")
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(_handler), trust_env=False)
    try:
        pkt = make_frame_packet("cam_img", width=16, height=16)
        res = client.process(pkt)
        assert res.rendered_image is not None
        assert res.extra["has_defect"] is True
        assert res.extra["has_alert"] is True
        assert res.extra["defect_box"] == [1, 2, 10, 12]
        assert len(res.alerts) == 1 and res.alerts[0].message == "crack detected"

        rule = DefectFlagRule({"cooldown_sec": 0.0})
        alerts = rule.evaluate(
            FrameInferenceSnapshot(
                stream_id="cam_img", stream_name="ImgCam", frame_id=1, mono_ts=1.0, wall_ts=1.0, result=res
            )
        )
        assert len(alerts) == 1
    finally:
        client.close()


def test_action_sequence_default_demo_interval_is_disabled() -> None:
    """Bug 1.4: ActionSequenceParams 默认关闭自动演示步进定时器（0.0）。"""
    assert ActionSequenceParams().demo_step_interval_sec == 0.0


def test_probe_rtsp_rejects_non_rtsp_and_link_local() -> None:
    """Bug 1.7: PipelineManager.probe_rtsp 强制前置 validate_rtsp_url 拦截非 RTSP 协议与元数据地址。"""
    mgr = PipelineManager(AppSettings(), LogHub(), InferenceServiceRegistry(driver_factories={}))
    with patch("cv_stream_base.core.pipeline.manager.av.open") as mock_open:
        for bad_url in ("file:///etc/passwd", "http://169.254.169.254/latest/meta-data/", "concat:a|b"):
            res = mgr.probe_rtsp(bad_url)
            assert res["ok"] is False
        mock_open.assert_not_called()


def test_loghub_lock_free_dispatch_and_incident_cap(make_hub: Callable[..., LogHub]) -> None:
    """Bug 1.1 & 3.1: 后台写盘/入库不持有 _lock，且 incident 文件数受配额上限约束。"""
    hub = make_hub(enable_incidents=True, incident_cooldown_sec=0.0)
    hub._max_incident_files = 3
    for idx in range(5):
        hub.emit_biz("ERROR", "algo", f"fault {idx}", code=ErrorCode.ALGO_RUNTIME_ERROR, deduplicate=False)
    assert hub.flush(timeout=5.0)
    incidents = list(hub.ai_incidents_dir.glob("*.json"))
    assert len(incidents) <= 3

    entered, release = threading.Event(), threading.Event()
    orig_write = hub._write_biz_entry

    def _slow_write(entry: Any, today: str) -> None:
        entered.set()
        release.wait(timeout=2.0)
        orig_write(entry, today)

    hub._write_biz_entry = _slow_write  # type: ignore[method-assign]
    hub.emit_biz("INFO", "test", "slow write", deduplicate=False)
    assert entered.wait(timeout=2.0)
    try:
        # 后台写盘阻塞期间，读取缓冲不应被 _lock 阻塞
        t0 = time.monotonic()
        _ = hub.get_recent_biz_logs(limit=5)
        assert (time.monotonic() - t0) < 0.5
    finally:
        release.set()
        hub._write_biz_entry = orig_write  # type: ignore[method-assign]


def test_health_503_restart_disabled_400_and_delete_cleanup(
    make_client: Callable[..., TestClient], make_hub: Callable[..., LogHub]
) -> None:
    """Bug 4.1 & 4.6: health 异常返回 503，重启禁用流返回 400，删停用流清理规则状态。"""
    client = make_client()
    app: Any = client.app

    # 1) 4.1: db_ok=False 时 /api/health 返回 503
    orig_health_check = app.state.db.health_check
    app.state.db.health_check = lambda: False
    try:
        degraded = client.get("/api/health")
        assert degraded.status_code == 503
        assert degraded.json()["status"] == "degraded"
    finally:
        app.state.db.health_check = orig_health_check

    # 2) 4.6: 重启禁用流返回 400 BAD_REQUEST，而非 500
    payload = make_stream_cfg("cam_dis", enabled=False).model_dump()
    assert client.post("/api/streams", json=payload).status_code == 200
    restart_res = client.post("/api/streams/cam_dis/restart")
    assert restart_res.status_code == 400
    assert restart_res.json()["code"] == ApiCode.BAD_REQUEST

    # 3) 4.6: 删除未运行流时同步清理 RuleStateHub 与 RuleCoordinator
    hub = make_hub()
    state_hub = RuleStateHub()
    coord = RuleCoordinator(multi_rule_specs=BUILTIN_MULTI_RULE_SPECS, log_hub=hub, rule_state_hub=state_hub)
    mgr = PipelineManager(
        AppSettings(logging=make_logging_config(hub.root_dir.parent)),
        hub,
        InferenceServiceRegistry(driver_factories={}),
        rule_coordinator=coord,
        rule_state_hub=state_hub,
    )
    mgr._configs["cam_stopped"] = make_stream_cfg("cam_stopped", enabled=False)
    state_hub.publish(
        RuleStateSnapshot(
            scope="single",
            owner_id="cam_stopped",
            rule_name="action_sequence",
            rule_label_key="api.rule.action_sequence_label",
            stream_ids=["cam_stopped"],
            current_state="A",
            visited_states=["A"],
            status="active",
            entered_at=1.0,
            updated_at=1.0,
        )
    )
    coord._latest["cam_stopped"] = FrameInferenceSnapshot(
        stream_id="cam_stopped",
        stream_name="Stopped",
        frame_id=1,
        mono_ts=1.0,
        wall_ts=1.0,
        result=AlgoResult(),
    )
    assert mgr.delete_stream("cam_stopped") is True
    assert state_hub.list_snapshots(stream_id="cam_stopped") == []
    assert "cam_stopped" not in coord._latest


def test_tier1_atomic_services_update_and_rollback(tmp_path: Path, make_hub: Callable[..., LogHub]) -> None:
    """Fix 4.4: apply_services_update 在 _op_lock 内原子执行校验/重载/落盘并在 DB 异常时回滚。"""
    db = AppDatabase(tmp_path / "app.db")
    try:
        hub = make_hub()
        old_cfg = InferenceServiceConfig(service_id="svc_a", name="A", driver="mock_json", enabled=True, params={})
        new_cfg = InferenceServiceConfig(service_id="svc_b", name="B", driver="mock_json", enabled=True, params={})
        reg = InferenceServiceRegistry(driver_factories={"mock_json": lambda _p: None})  # type: ignore[arg-type, return-value]
        reg.configure([old_cfg])
        db.replace_inference_services([old_cfg])
        mgr = PipelineManager(AppSettings(), hub, reg, db=db)

        orig_replace = db.replace_inference_services
        lock_states: list[bool] = []

        def _failing_replace(_items: list[InferenceServiceConfig]) -> None:
            # _op_lock 为 RLock，需在另一线程检测是否已被当前调用线程独占持有
            def _probe() -> None:
                acquired = mgr._op_lock.acquire(blocking=False)
                if acquired:
                    mgr._op_lock.release()
                lock_states.append(not acquired)

            t = threading.Thread(target=_probe)
            t.start()
            t.join(timeout=2.0)
            raise RuntimeError("disk full")

        db.replace_inference_services = _failing_replace  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="disk full"):
            mgr.apply_services_update([new_cfg], db=db)
        assert lock_states == [True]
        # 注册表已回滚到旧服务配置
        assert reg.get_service("svc_a") is not None
        assert reg.get_service("svc_b") is None

        db.replace_inference_services = orig_replace  # type: ignore[method-assign]
        applied = mgr.apply_services_update([new_cfg], db=db)
        assert [s.service_id for s in applied] == ["svc_b"]
        assert [s.service_id for s in db.list_inference_services()] == ["svc_b"]
    finally:
        db.close()


def test_tier1_biz_logs_ts_index_exists(tmp_path: Path) -> None:
    """Fix 3.4: SQLite 初始化应创建 idx_biz_logs_ts 独立时间倒序索引。"""
    db = AppDatabase(tmp_path / "idx.db")
    try:
        rows = db._conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='biz_logs'").fetchall()
        names = {row["name"] for row in rows}
        assert "idx_biz_logs_ts" in names
    finally:
        db.close()


def test_tier1_video_publisher_missing_ffmpeg_and_config_version() -> None:
    """Fix 2.3: 缺失 ffmpeg 时显式置 running=False 且拒绝 push，参数 setter 递增 _config_version。"""
    pub = VideoPublisher("cam_missing", ffmpeg_bin="/nonexistent/ffmpeg-binary-xyz")
    pub.start()
    metrics = pub.get_metrics()
    assert metrics["running"] is False
    assert pub.is_running() is False
    assert metrics["last_error"]
    assert pub.push(np.zeros((16, 16, 3), dtype=np.uint8)) is False

    v0 = pub._config_version
    pub.set_fps(15.0).set_bitrate("4M").set_encoder("libx264")
    assert pub._config_version == v0 + 3


def test_tier1_service_endpoint_mask_and_restore() -> None:
    """Fix 1.8: _mask_service_dump 脱敏 endpoint 凭据，未修改脱敏 URL 时回填原凭据。"""
    raw_ep = "http://admin:secret123@10.0.0.8:9000/infer?api_key=abc999"
    cfg = InferenceServiceConfig(
        service_id="http_1",
        name="HTTP",
        driver="http_json",
        enabled=True,
        params={"endpoint": raw_ep, "headers": {"Authorization": "Bearer topsecret"}},
    )
    dumped = _mask_service_dump(cfg.model_dump())
    assert dumped["params"]["endpoint"] == "http://admin:***@10.0.0.8:9000/infer?api_key=***"
    assert dumped["params"]["headers"]["Authorization"] == "***"

    from cv_stream_base.inference.registry import _ManagedService

    old_entry = _ManagedService(config=cfg, output_mode="json", client=None, display_map={})
    submitted = InferenceServiceConfig.model_validate(dumped)
    restored = _restore_masked_headers(submitted, old_entry)
    assert restored.params["endpoint"] == raw_ep
    assert restored.params["headers"]["Authorization"] == "Bearer topsecret"


def test_tier1_503_code_and_fingerprint_nested_params() -> None:
    """Fix 4.7: 通用 503 映射 SERVICE_UNAVAILABLE，fingerprint 支持嵌套 dict/list。"""
    assert _status_to_api_code(503) == ApiCode.SERVICE_UNAVAILABLE

    snap = RuleStateSnapshot(
        scope="single",
        owner_id="cam_1",
        rule_name="demo",
        rule_label_key="api.rule.demo",
        stream_ids=["cam_1"],
        current_state="S1",
        visited_states=["S1"],
        detail_params={"nested": {"a": [1, 2, {"b": "c"}]}, "tags": ["x", "y"]},
    )
    fp = snap.fingerprint()
    assert isinstance(hash(fp), int)


def test_tier2_rtsp_timeout_cap_and_draining_thread_wait() -> None:
    """Fix 2.1: RTSP C 层超时封顶 5s，stop 超时残留线程会被 start() 接管等待释放。"""
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam_t2", stream_id="cam_t2")
    stream.set_read_timeout(120.0)
    opts = stream._build_av_options()
    assert opts["timeout"] == "5000000"
    assert opts["rw_timeout"] == "5000000"

    entered, release = threading.Event(), threading.Event()
    calls = 0

    def _slow_open(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            release.wait(timeout=2.0)
        raise RuntimeError("open aborted")

    with patch("cv_stream_base.core.ingest.rtsp_stream.av.open", side_effect=_slow_open):
        stream.start()
        assert entered.wait(timeout=1.0)
        stream.stop(timeout=0.02)
        assert len(stream._draining_threads) == 1
        # 延迟 50ms 后释放旧线程，下一次 start() 应等待旧线程退出后才继续
        threading.Timer(0.05, release.set).start()
        stream.start()
        assert stream._draining_threads == []
        stream.stop(timeout=1.0)


def test_tier2_pipe_write_timeout_and_hw_encoder_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix 2.2: 阻塞管道写超时抛出 TimeoutError；自动硬编连续失败后回退 libx264。"""
    import os

    r_fd, w_fd = os.pipe()
    try:
        with os.fdopen(w_fd, "wb", buffering=0) as writer:
            # 1) 验证三维 BGR 帧 memoryview 在非阻塞短写（>64KB 跨多次 os.write）下字节完整无截断
            frame_3d = np.arange(240 * 320 * 3, dtype=np.uint8).reshape((240, 320, 3))
            received = bytearray()

            def _reader() -> None:
                while len(received) < frame_3d.nbytes:
                    chunk_read = os.read(r_fd, 65536)
                    if not chunk_read:
                        break
                    received.extend(chunk_read)

            reader_thread = threading.Thread(target=_reader)
            reader_thread.start()
            _write_all(writer, memoryview(frame_3d), timeout=2.0)
            reader_thread.join(timeout=2.0)
            assert bytes(received) == frame_3d.tobytes()

            # 2) 无人消费时写满内核管道缓冲直至触发 TimeoutError
            chunk = b"x" * (1024 * 1024)
            with pytest.raises(TimeoutError, match="timed out"):
                _write_all(writer, chunk, timeout=0.05)
    finally:
        os.close(r_fd)

    pub = VideoPublisher("cam_hw")
    monkeypatch.setattr(
        "cv_stream_base.core.publish.video_publisher.detect_best_h264_encoder",
        lambda _bin: "h264_nvenc",
    )
    _, _, _, enc1 = pub._prepare_push_session()
    assert enc1 == "h264_nvenc"
    pub._record_hw_startup_failure("h264_nvenc")
    pub._record_hw_startup_failure("h264_nvenc")
    _, _, _, enc2 = pub._prepare_push_session()
    assert enc2 == "libx264"


def test_tier2_http_client_4xx_cb_isolation_and_image_dim_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix 2.6: 4xx 与畸形 JSON 不触发共享熔断器，超大尺寸图像头在解码前被拦截。"""
    import io

    from PIL import Image

    client = HttpInferenceClient(
        {
            "endpoint": "http://127.0.0.1:9000/infer",
            "circuit_breaker_threshold": 1,
            "max_concurrency": 1,
        }
    )
    client._client.close()
    client._client = httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(400, text="bad request")),
        trust_env=False,
    )
    try:
        pkt = make_frame_packet("cam_4xx", width=16, height=16)
        with pytest.raises(httpx.HTTPStatusError):
            client.process(pkt)
        assert client._consecutive_failures == 0
        assert client._cb_half_open_probing is False
    finally:
        client.close()

    # 模拟 9000x9000 超大分辨率 PNG 触发安全拦截，且不调用 cv2.imdecode
    buf = io.BytesIO()
    Image.new("RGB", (9000, 10)).save(buf, format="PNG")
    big_png = buf.getvalue()
    img_client = HttpInferenceClient({"endpoint": "http://127.0.0.1:9000/render"}, response_mode="image")
    img_client._client.close()
    img_client._client = httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=big_png)),
        trust_env=False,
    )
    try:
        with patch("cv_stream_base.inference.http_client.cv2.imdecode") as mock_imdecode:
            with pytest.raises(ValueError, match="exceed safety limit"):
                img_client.process(make_frame_packet("cam_bomb", width=16, height=16))
            mock_imdecode.assert_not_called()
        assert img_client._consecutive_failures == 0
    finally:
        img_client.close()


def test_tier2_loghub_isolates_alert_events_when_debug_queue_full(
    tmp_path: Path, make_hub: Callable[..., LogHub]
) -> None:
    """Fix 3.2: 普通 dev 日志队列满时，record_event() 仍经独立队列持久化到 SQLite events 表。"""
    db = AppDatabase(tmp_path / "events.db")
    try:
        hub = make_hub(db=db)
        # 故意填满普通写队列，模拟日志风暴
        while not hub._write_queue.full():
            hub._write_queue.put_nowait(("dev", ("noise", 20, "flood")))
        hub.record_event(stream_id="cam_alert", event_type="defect", level="ERROR", summary="critical defect")
        assert hub.flush(timeout=5.0)
        events = db.query_events(stream_id="cam_alert", limit=10)
        assert len(events) == 1
        assert events[0]["summary"] == "critical defect"
    finally:
        db.close()


def test_extensibility_polygon_layer_and_extra_layers() -> None:
    """扩展钩子 2: FrameRenderer 内置 PolygonLayer 并支持 extra_layers 注入自定义图层。"""
    from cv_stream_base.core.pipeline import FrameRenderer

    drawn_custom: list[str] = []

    class _MarkerLayer:
        def draw(self, canvas: Any, packet: Any, result: Any, *, stream_name: str = "") -> None:
            drawn_custom.append(stream_name or packet.stream_id)
            canvas[0:4, 0:4] = (255, 0, 0)

    renderer = FrameRenderer(show_hud=False, extra_layers=[_MarkerLayer()])
    pkt = make_frame_packet("cam_poly", width=100, height=100)
    res = AlgoResult(
        extra={
            "polygons": [
                {"points": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]], "alert": True, "label": "ZoneA"},
                {"points": [[1, 2]]},  # 畸形多边形应安全跳过
            ]
        }
    )
    out = renderer.render(pkt, res, stream_name="PolyCam")
    assert drawn_custom == ["PolyCam"]
    assert tuple(int(v) for v in out[1, 1]) == (255, 0, 0)
    # 多边形顶点内部应被半透明红色叠加（B=40, G=50, R=235 混合后 R > 0）
    assert int(out[30, 30, 2]) > 0


def test_extensibility_render_before_alert_snapshot_and_quota(tmp_path: Path, make_hub: Callable[..., LogHub]) -> None:
    """扩展钩子 3: 先渲染再派发告警，告警抓拍落盘并受配额上限约束且回填 events.image_path。"""
    from cv_stream_base.config import MediaMtxConfig
    from cv_stream_base.core.pipeline import StreamPipeline
    from cv_stream_base.core.pipeline.models import AlgoAlert

    db = AppDatabase(tmp_path / "snap.db")
    hub = make_hub(db=db)
    snap_dir = tmp_path / "snapshots"

    class _MockClient:
        def process(self, packet: Any) -> AlgoResult:
            _ = packet
            return AlgoResult(
                extra={"polygons": [{"points": [[10, 10], [60, 10], [60, 60], [10, 60]], "alert": True}]},
                alerts=[AlgoAlert(message="intrusion", level="ERROR", detail={"rule": "fence"})],
            )

        def close(self) -> None:
            return None

    pipe = StreamPipeline(
        make_stream_cfg("cam_snap", publish_enabled=False),
        inference_client=_MockClient(),
        mediamtx=MediaMtxConfig(),
        ffmpeg_bin="ffmpeg",
        log_hub=hub,
        db=db,
        alert_snapshot_dir=snap_dir,
        alert_snapshot_max_files=2,
    )
    try:
        for fid in (1, 2, 3):
            pkt = make_frame_packet("cam_snap", frame_id=fid, width=80, height=80)
            assert pipe._process_packet(pkt, pipe._run_generation, pipe._stop_event) is True
        assert hub.flush(timeout=5.0)
        jpgs = list(snap_dir.glob("*.jpg"))
        assert len(jpgs) == 2
        events = db.query_events(stream_id="cam_snap", limit=10)
        assert len(events) == 3
        assert all(ev["image_path"] for ev in events)
        assert {Path(ev["image_path"]).name for ev in events if Path(ev["image_path"]).exists()} == {
            p.name for p in jpgs
        }
    finally:
        hub.close()
        db.close()


def test_extensibility_create_app_extra_specs_and_layers(tmp_path: Path) -> None:
    """扩展钩子 1: create_app 支持注入自定义驱动/单流/跨流规则与叠加图层，且不污染内置字典。"""
    from pydantic import BaseModel

    from cv_stream_base.config import LoggingConfig, StorageConfig
    from cv_stream_base.inference import BUILTIN_INFERENCE_SPECS, InferenceSpec
    from cv_stream_base.main import create_app
    from cv_stream_base.rules import BUILTIN_MULTI_RULE_SPECS, BUILTIN_SINGLE_RULE_SPECS, RuleSpec

    class _DummyParams(BaseModel):
        threshold: float = 0.5

    class _CustomLayer:
        def draw(self, canvas: Any, packet: Any, result: Any, *, stream_name: str = "") -> None:
            return None

    custom_inf = InferenceSpec(
        name="custom_ext_driver",
        label_key="api.inference.mock_json_label",
        description_key="api.inference.mock_json_desc",
        params_model=_DummyParams,
        factory=lambda _p: None,  # type: ignore[arg-type, return-value]
        output_mode="json",
    )
    custom_single = RuleSpec(
        name="custom_ext_single",
        scope="single",
        label_key="api.rule.defect_flag_label",
        description_key="api.rule.defect_flag_desc",
        params_model=_DummyParams,
        factory=lambda _p: None,  # type: ignore[arg-type, return-value]
        supported_modes=("json",),
    )
    custom_multi = RuleSpec(
        name="custom_ext_multi",
        scope="multi",
        label_key="api.rule.multi_co_alert_label",
        description_key="api.rule.multi_co_alert_desc",
        params_model=_DummyParams,
        factory=lambda _p: None,  # type: ignore[arg-type, return-value]
        supported_modes=("json",),
    )

    cfg = AppSettings(
        storage=StorageConfig(db_path=str(tmp_path / "ext.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs")),
    )
    app = create_app(
        cfg,
        extra_inference_specs={"custom_ext_driver": custom_inf},
        extra_single_rules={"custom_ext_single": custom_single},
        extra_multi_rules={"custom_ext_multi": custom_multi},
        extra_overlay_layers=[_CustomLayer()],
        auto_start_streams=False,
    )
    with TestClient(app) as client:
        meta = client.get("/api/streams/meta").json()
        assert "custom_ext_driver" in [item["name"] for item in meta["inference_drivers"]]
        assert "custom_ext_single" in [item["name"] for item in meta["single_rules"]]
        assert "custom_ext_multi" in [item["name"] for item in meta["multi_rules"]]
    assert "custom_ext_driver" not in BUILTIN_INFERENCE_SPECS
    assert "custom_ext_single" not in BUILTIN_SINGLE_RULE_SPECS
    assert "custom_ext_multi" not in BUILTIN_MULTI_RULE_SPECS


def test_pipeline_manager_per_stream_lock_and_parallel_stop_all(tmp_path: Path) -> None:
    """验证 PipelineManager 按流细粒度锁互不阻塞，且 stop_all() 并发停止多路管线。"""
    import threading
    import time

    from cv_stream_base.config import AppSettings, LoggingConfig, StorageConfig
    from cv_stream_base.core.logging import LogHub
    from cv_stream_base.core.pipeline import PipelineManager
    from cv_stream_base.inference import InferenceServiceRegistry

    settings = AppSettings(
        storage=StorageConfig(db_path=str(tmp_path / "pm.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs")),
    )
    log_hub = LogHub(settings.logging)
    registry = InferenceServiceRegistry(driver_factories={})
    manager = PipelineManager(settings, log_hub, registry)

    cam1_entered = threading.Event()
    cam1_release = threading.Event()
    cam2_stopped = threading.Event()

    class _BlockingPipeline:
        def __init__(self, stream_id: str) -> None:
            self.stream_id = stream_id

        def stop(self) -> None:
            if self.stream_id == "cam_slow":
                cam1_entered.set()
                cam1_release.wait(timeout=2.0)
            else:
                cam2_stopped.set()

    manager._pipelines["cam_slow"] = _BlockingPipeline("cam_slow")  # type: ignore[assignment]
    manager._pipelines["cam_fast"] = _BlockingPipeline("cam_fast")  # type: ignore[assignment]

    try:
        t1 = threading.Thread(target=manager.stop_stream, args=("cam_slow",))
        t1.start()
        assert cam1_entered.wait(timeout=1.0)
        # cam_slow 停流阻塞期间，cam_fast 停流不受全局锁影响应立即完成
        assert manager.stop_stream("cam_fast") is True
        assert cam2_stopped.is_set()
        cam1_release.set()
        t1.join(timeout=2.0)

        # stop_all() 并发停止 4 路各睡 0.15s，总耗时应显著低于串行 0.6s
        class _SleepPipeline:
            def stop(self) -> None:
                time.sleep(0.15)

        for i in range(4):
            manager._pipelines[f"p{i}"] = _SleepPipeline()  # type: ignore[assignment]
        t0 = time.monotonic()
        manager.stop_all()
        elapsed = time.monotonic() - t0
        assert elapsed < 0.45
        assert manager._pipelines == {}
    finally:
        cam1_release.set()
        registry.close()
        log_hub.close()
