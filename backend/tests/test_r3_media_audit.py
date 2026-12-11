from __future__ import annotations

import io
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from pydantic import BaseModel

from cv_stream_base.config import (
    AppSettings,
    InferenceServiceConfig,
    RuleBindingConfig,
    StreamItemConfig,
)
from cv_stream_base.core.ingest.models import AspectMode, FramePacket, StreamState
from cv_stream_base.core.ingest.rtsp_stream import RtspStream
from cv_stream_base.core.ingest.transforms import transform_frame
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.manager import PipelineManager, _preserve_masked_password
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection
from cv_stream_base.core.pipeline.renderer import BBoxLayer, FrameRenderer, HudLayer
from cv_stream_base.core.pipeline.runner import StreamPipeline
from cv_stream_base.core.publish.video_publisher import (
    _DETECTED_ENCODER_CACHE,
    VideoPublisher,
    _write_all,
    detect_best_h264_encoder,
)
from cv_stream_base.inference import InferenceServiceRegistry, InferenceSpec
from cv_stream_base.mock_rtsp import cli as mock_cli
from cv_stream_base.mock_rtsp.publisher import SyntheticRtspFeeder, VideoFileRtspFeeder
from cv_stream_base.rules import RuleSpec
from cv_stream_base.rules.models import FrameInferenceSnapshot

# ---------------------------------------------------------------------------
# 1. RtspStream hardening
# ---------------------------------------------------------------------------


def test_rtsp_stream_uses_timeout_option_and_slice_threads() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    opts = stream._build_av_options()
    assert "timeout" in opts
    assert "stimeout" not in opts
    assert opts["timeout"] == "5000000"

    fake_video_stream = SimpleNamespace(thread_type="AUTO")
    fake_container = MagicMock()
    fake_container.streams.video = [fake_video_stream]

    def _demux(_vs: Any) -> list[Any]:
        stream._stop_event.set()
        return []

    fake_container.demux.side_effect = _demux

    with patch("cv_stream_base.core.ingest.rtsp_stream.av.open", return_value=fake_container):
        stream.start()
        if stream._thread is not None:
            stream._thread.join(timeout=2.0)
        stream.stop()

    assert fake_video_stream.thread_type == "SLICE"


def test_rtsp_stream_stop_timeout_does_not_wedge_restart_or_overwrite_state() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    entered_open = threading.Event()
    release_open = threading.Event()

    def _slow_open(*_args: Any, **_kwargs: Any) -> Any:
        entered_open.set()
        release_open.wait(timeout=2.0)
        raise RuntimeError("late failure")

    with patch("cv_stream_base.core.ingest.rtsp_stream.av.open", side_effect=_slow_open):
        stream.start()
        assert entered_open.wait(timeout=1.0)
        # stop() times out while av.open is blocked, must clear _thread and set STOPPED
        stream.stop(timeout=0.05)
        assert stream._thread is None
        assert stream.get_metrics()["state"] == StreamState.STOPPED.value

        # Release zombie thread and ensure it cannot overwrite STOPPED
        release_open.set()
        time.sleep(0.05)
        assert stream.get_metrics()["state"] == StreamState.STOPPED.value


def test_rtsp_stream_stop_checked_immediately_after_av_open() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    fake_video_stream = SimpleNamespace(thread_type="AUTO")
    fake_container = MagicMock()
    fake_container.streams.video = [fake_video_stream]

    def _open_and_stop(*_args: Any, **_kwargs: Any) -> Any:
        stream._stop_event.set()
        return fake_container

    with patch("cv_stream_base.core.ingest.rtsp_stream.av.open", side_effect=_open_and_stop):
        stream.start()
        if stream._thread is not None:
            stream._thread.join(timeout=2.0)

    fake_container.demux.assert_not_called()
    assert fake_video_stream.thread_type == "AUTO"


def test_rtsp_stream_concurrent_consumers_with_last_frame_id() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    pkt1 = FramePacket(
        image=np.zeros((16, 16, 3), dtype=np.uint8),
        stream_id="cam1",
        frame_id=1,
        capture_ts=time.time(),
    )
    pkt2 = FramePacket(
        image=np.zeros((16, 16, 3), dtype=np.uint8),
        stream_id="cam1",
        frame_id=2,
        capture_ts=time.time(),
    )
    stream._publish_slot(pkt1)
    c1 = stream.get_latest_frame(timeout=0.1, only_new=True, last_frame_id=0)
    c2 = stream.get_latest_frame(timeout=0.1, only_new=True, last_frame_id=0)
    assert c1 is pkt1
    assert c2 is pkt1
    # Same cursor gets None when no newer frame exists
    assert stream.get_latest_frame(timeout=0.02, only_new=True, last_frame_id=1) is None
    stream._publish_slot(pkt2)
    assert stream.get_latest_frame(timeout=0.1, only_new=True, last_frame_id=1) is pkt2


# ---------------------------------------------------------------------------
# 2. Transforms single-channel (H, W, 1) preservation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode",
    [AspectMode.KEEP, AspectMode.STRETCH, AspectMode.LETTERBOX, AspectMode.CENTER_CROP],
)
def test_transform_frame_preserves_single_channel_3d_shape(mode: AspectMode) -> None:
    img = np.zeros((100, 200, 1), dtype=np.uint8)
    out = transform_frame(img, width=80, height=80, aspect_mode=mode)
    assert out.ndim == 3
    assert out.shape[2] == 1


# ---------------------------------------------------------------------------
# 3. VideoPublisher hardening
# ---------------------------------------------------------------------------


def test_write_all_handles_partial_writes_and_zero_bytes() -> None:
    class _PartialPipe(io.RawIOBase):
        def __init__(self, chunks: list[int]) -> None:
            self._chunks = chunks
            self.buf = bytearray()

        def write(self, b: Any) -> int:
            n = self._chunks.pop(0)
            if n > 0:
                self.buf.extend(bytes(b)[:n])
            return n

    pipe = _PartialPipe([3, 4, 3])
    _write_all(pipe, b"0123456789")
    assert bytes(pipe.buf) == b"0123456789"

    zero_pipe = _PartialPipe([0])
    with pytest.raises(BrokenPipeError):
        _write_all(zero_pipe, b"abc")


def test_video_publisher_command_options_and_terminate_order() -> None:
    pub = VideoPublisher("cam1").set_encoder("h264_videotoolbox")
    with pub._metrics_lock:
        pub._metrics.encoder = "h264_videotoolbox"
    cmd_vt = pub.build_ffmpeg_command()
    assert "-timeout" in cmd_vt
    assert "-rw_timeout" not in cmd_vt
    assert "-bf" in cmd_vt
    assert "0" in cmd_vt

    with pub._metrics_lock:
        pub._metrics.encoder = "h264_qsv"
    cmd_qsv = pub.build_ffmpeg_command()
    assert "-preset" in cmd_qsv and "veryfast" in cmd_qsv
    assert "-bf" in cmd_qsv

    # _terminate_process must terminate child BEFORE closing stdin, and defer stderr close when _stderr_thread owns it
    events: list[str] = []
    proc = MagicMock()
    proc.poll.return_value = None
    proc.terminate.side_effect = lambda: events.append("terminate")
    proc.wait.side_effect = lambda timeout=None: events.append("wait") or 0
    proc.stdin.close.side_effect = lambda: events.append("stdin_close")
    proc.stderr.close.side_effect = lambda: events.append("stderr_close")
    pub._proc = proc
    pub._stderr_thread = threading.Thread(target=lambda: None)
    pub._terminate_process()
    assert events.index("terminate") < events.index("stdin_close")
    assert "stderr_close" not in events


def test_detect_best_h264_encoder_per_candidate_timeout_and_no_poison_cache() -> None:
    _DETECTED_ENCODER_CACHE.clear()
    fake_bin = "/tmp/fake_ffmpeg_r3_test"

    def _fake_run(cmd: list[str], **_kwargs: Any) -> Any:
        if "-encoders" in cmd:
            return SimpleNamespace(stdout=" V..... h264_nvenc\n V..... h264_qsv\n", returncode=0)
        enc = cmd[cmd.index("-c:v") + 1]
        if enc == "h264_nvenc":
            raise subprocess.TimeoutExpired(cmd, timeout=5)
        return SimpleNamespace(returncode=0)

    with (
        patch("cv_stream_base.core.publish.video_publisher.resolve_ffmpeg_binary", return_value=fake_bin),
        patch("cv_stream_base.core.publish.video_publisher.subprocess.run", side_effect=_fake_run),
    ):
        assert detect_best_h264_encoder(fake_bin) == "h264_qsv"

    _DETECTED_ENCODER_CACHE.clear()
    with (
        patch("cv_stream_base.core.publish.video_publisher.resolve_ffmpeg_binary", return_value=fake_bin),
        patch("cv_stream_base.core.publish.video_publisher.subprocess.run", side_effect=OSError("boom")),
    ):
        assert detect_best_h264_encoder(fake_bin) == "libx264"
        assert fake_bin not in _DETECTED_ENCODER_CACHE


# ---------------------------------------------------------------------------
# 4. Renderer hardening
# ---------------------------------------------------------------------------


def test_renderer_z_order_bgra_gray_non_uint8_and_tiny_frame() -> None:
    class _CoverLayer:
        def draw(self, canvas: np.ndarray, packet: FramePacket, result: AlgoResult, *, stream_name: str = "") -> None:
            # Paint solid blue over the entire canvas after BBoxLayer
            canvas[:] = (255, 0, 0) if canvas.ndim == 3 and canvas.shape[2] == 3 else 128

    pkt = FramePacket(
        image=np.zeros((120, 160, 3), dtype=np.uint8),
        stream_id="cam1",
        frame_id=1,
        capture_ts=time.time(),
    )
    res = AlgoResult(
        detections=[
            Detection(label="person", display_label="人员\n告警", score=0.95, bbox=[10, 60, 80, 110]),
        ],
        inference_ms=5.0,
    )
    # Z-order: BBoxLayer -> CoverLayer -> HudLayer; CoverLayer must completely cover BBoxLayer's text
    renderer = FrameRenderer(layers=[BBoxLayer(), _CoverLayer(), HudLayer()])
    out = renderer.render(pkt, res, stream_name="测试")
    # Below HUD bar (y >= 40), CoverLayer blue (255, 0, 0) must remain intact (no late BBox text bleed-through)
    assert np.all(out[50:, :] == np.array([255, 0, 0], dtype=np.uint8))

    # BGRA, (H, W, 1), float32, and tiny frame (h=3 < 5) must all render without raising
    for arr in [
        np.zeros((80, 120, 4), dtype=np.uint8),
        np.zeros((80, 120, 1), dtype=np.uint8),
        np.zeros((80, 120, 3), dtype=np.float32),
        np.zeros((3, 120, 3), dtype=np.uint8),
    ]:
        p = FramePacket(image=arr, stream_id="cam1", frame_id=1, capture_ts=time.time())
        rendered = FrameRenderer().render(p, res, stream_name="测试")
        assert rendered.shape[:2] == arr.shape[:2]


# ---------------------------------------------------------------------------
# 5. StreamPipeline runner hardening
# ---------------------------------------------------------------------------


def test_stream_pipeline_restartable_rule_isolation_and_capture_ts() -> None:
    log_hub = LogHub()
    cfg = StreamItemConfig(
        stream_id="cam_r3",
        name="Cam R3",
        rtsp_url="rtsp://127.0.0.1:8554/live/cam_r3",
        inference_service_id="svc1",
        publish_enabled=False,
    )
    client = MagicMock()
    captured_wall = 1700000000.5
    captured_mono = 12345.67
    pkt = FramePacket(
        image=np.zeros((32, 32, 3), dtype=np.uint8),
        stream_id="cam_r3",
        frame_id=1,
        capture_ts=captured_wall,
        extra={"capture_mono_ts": captured_mono},
    )

    seen_snapshots: list[FrameInferenceSnapshot] = []
    good_alert_dispatched = threading.Event()

    class _BadRule:
        def evaluate(self, _snap: FrameInferenceSnapshot) -> list[AlgoAlert]:
            raise RuntimeError("rule 1 boom")

        def reset(self) -> None:
            pass

    class _GoodRule:
        def evaluate(self, snap: FrameInferenceSnapshot) -> list[AlgoAlert]:
            seen_snapshots.append(snap)
            return [
                AlgoAlert(level="INFO", message="ok1"),
                AlgoAlert(level="INFO", message="ok2"),
            ]

        def reset(self) -> None:
            pass

    coordinator = MagicMock()
    client.process.return_value = AlgoResult(detections=[], inference_ms=1.0)

    pipeline = StreamPipeline(
        cfg,
        inference_client=client,
        mediamtx=AppSettings().mediamtx,
        ffmpeg_bin="ffmpeg",
        log_hub=log_hub,
        rules=[_BadRule(), _GoodRule()],  # type: ignore[list-item]
        rule_coordinator=coordinator,
    )

    call_count = 0

    def _get_frame(*_args: Any, **_kwargs: Any) -> FramePacket | None:
        nonlocal call_count
        call_count += 1
        if call_count in (1, 3):
            return pkt
        good_alert_dispatched.set()
        time.sleep(0.01)
        return None

    with (
        patch.object(pipeline.ingest, "start"),
        patch.object(pipeline.ingest, "stop"),
        patch.object(pipeline.ingest, "get_latest_frame", side_effect=_get_frame),
    ):
        pipeline.start()
        assert good_alert_dispatched.wait(timeout=2.0)
        pipeline.stop()
        client.close.assert_not_called()

        # Restartable cleanly
        good_alert_dispatched.clear()
        pipeline.start()
        assert good_alert_dispatched.wait(timeout=2.0)
        pipeline.stop()

    assert len(seen_snapshots) >= 2
    assert seen_snapshots[0].wall_ts == captured_wall
    assert seen_snapshots[0].mono_ts == captured_mono
    assert coordinator.publish.call_count >= 2
    log_hub.close()


# ---------------------------------------------------------------------------
# 6. PipelineManager hardening
# ---------------------------------------------------------------------------


def test_preserve_masked_password_ipv6_empty_user_and_at_in_path() -> None:
    # IPv6 host
    assert (
        _preserve_masked_password("rtsp://admin:***@[::1]:8554/s2", "rtsp://admin:sec@ret@[::1]:554/s1")
        == "rtsp://admin:sec@ret@[::1]:8554/s2"
    )
    # Empty username
    assert (
        _preserve_masked_password("rtsp://:***@10.0.0.1/s2", "rtsp://:mysecret@10.0.0.1/s1")
        == "rtsp://:mysecret@10.0.0.1/s2"
    )
    # '@' inside path/query
    assert (
        _preserve_masked_password("rtsp://admin:***@10.0.0.1/p@th?q=@1", "rtsp://admin:pw@10.0.0.1/s1")
        == "rtsp://admin:pw@10.0.0.1/p@th?q=@1"
    )


def test_manager_multi_rule_compat_restart_disabled_import_and_probe() -> None:
    log_hub = LogHub()
    svc_img = InferenceServiceConfig(service_id="svc_img", name="Img", driver="http_image", endpoint="http://x")
    settings = AppSettings(inference_services=[svc_img])

    class _EmptyParams(BaseModel):
        pass

    inf_specs = {
        "http_image": InferenceSpec(
            name="http_image",
            output_mode="image",
            label_key="inf.http_image.label",
            description_key="inf.http_image.desc",
            params_model=_EmptyParams,
            factory=lambda _p: MagicMock(),
        )
    }
    registry = InferenceServiceRegistry(
        driver_factories={"http_image": lambda _p: MagicMock()},
        driver_specs=inf_specs,
    )
    registry.configure([svc_img])

    coordinator = MagicMock()
    coordinator.list_rules.return_value = [
        {"rule_id": "mr1", "rule": "json_only_multi", "enabled": True, "stream_ids": ["cam1"]}
    ]

    multi_specs = {
        "json_only_multi": RuleSpec(
            name="json_only_multi",
            scope="multi",
            supported_modes=("json",),
            label_key="rule.multi.zone_linkage.label",
            description_key="rule.multi.zone_linkage.desc",
            params_model=_EmptyParams,
            factory=lambda _p: MagicMock(),
        )
    }
    single_specs = {
        "noop": RuleSpec(
            name="noop",
            scope="single",
            supported_modes=("json", "image"),
            label_key="rule.single.person_alert.label",
            description_key="rule.single.person_alert.desc",
            params_model=_EmptyParams,
            factory=lambda _p: MagicMock(),
        )
    }
    manager = PipelineManager(
        settings,
        log_hub,
        registry,
        inference_specs=inf_specs,
        single_rule_specs=single_specs,
        multi_rule_specs=multi_specs,
        rule_coordinator=coordinator,
    )

    # 1) _validate_stream_processing rejects multi-stream rule mode conflict
    cam1 = StreamItemConfig(
        stream_id="cam1",
        name="Cam1",
        rtsp_url="rtsp://127.0.0.1:8554/cam1",
        inference_service_id="svc_img",
        enabled=False,
        rules=[RuleBindingConfig(rule="noop")],
    )
    with pytest.raises(ValueError):
        manager.upsert_stream(cam1)

    # 2) restart_stream raises ValueError when cfg.enabled is False
    coordinator.list_rules.return_value = []
    manager.upsert_stream(cam1)
    with pytest.raises(ValueError, match="disabled"):
        manager.restart_stream("cam1")

    # 3) import_streams rejects duplicate stream_ids and preserves old streams on failure
    with pytest.raises(ValueError, match="Duplicate"):
        manager.import_streams([cam1, cam1], replace=True)

    cam2 = cam1.model_copy(update={"stream_id": "cam2", "name": "Cam2"})
    with (
        patch.object(manager, "upsert_stream", side_effect=RuntimeError("mid-import fail")),
        pytest.raises(RuntimeError, match="mid-import fail"),
    ):
        manager.import_streams([cam2], replace=True)
    # cam1 must still be present because delete happens AFTER upserts
    assert manager.get_stream_config("cam1") is not None

    # 4) probe_rtsp uses timeout (not stimeout) and requires >= 1 decoded frame
    fake_vs = SimpleNamespace(width=640, height=480, average_rate=25, codec_context=SimpleNamespace(name="h264"))
    fake_container = MagicMock()
    fake_container.streams.video = [fake_vs]
    fake_container.decode.return_value = []

    with patch("cv_stream_base.core.pipeline.manager.av.open", return_value=fake_container) as mock_open:
        res = manager.probe_rtsp("rtsp://127.0.0.1:8554/cam1")
        assert res["ok"] is False
        passed_opts = mock_open.call_args.kwargs["options"]
        assert "timeout" in passed_opts
        assert "stimeout" not in passed_opts

    log_hub.close()


# ---------------------------------------------------------------------------
# 7. mock_rtsp publisher & cli hardening
# ---------------------------------------------------------------------------


def test_mock_rtsp_drop_validation_and_cli_checks(tmp_path: Path, capsys: Any) -> None:
    with pytest.raises(ValueError, match="drop_every_sec"):
        VideoFileRtspFeeder(tmp_path / "a.mp4", rtsp_url="rtsp://127.0.0.1:8554/a", drop_every_sec=-1.0)
    with pytest.raises(ValueError, match="drop_duration_sec"):
        SyntheticRtspFeeder("s1", rtsp_url="rtsp://127.0.0.1:8554/s1", drop_duration_sec=float("nan"))

    # CLI warns when --fps is passed without --reencode and ignores directories passed to --file
    video_file = tmp_path / "sample.mp4"
    video_file.write_bytes(b"fake")
    sub_dir = tmp_path / "subdir"
    sub_dir.mkdir()

    fake_feeder = MagicMock()
    with (
        patch.object(sys, "argv", ["mock-rtsp", "--file", str(sub_dir), "--file", str(video_file), "--fps", "15"]),
        patch("cv_stream_base.mock_rtsp.cli.VideoFileRtspFeeder", return_value=fake_feeder),
        patch("cv_stream_base.mock_rtsp.cli.time.sleep", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        mock_cli.main()
    err_out = capsys.readouterr().err
    assert "not a regular file" in err_out
    assert "--fps has no effect" in err_out
    fake_feeder.stop.assert_called_once()
