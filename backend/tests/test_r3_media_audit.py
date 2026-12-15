from __future__ import annotations

import io
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from conftest import FailingRule, make_frame_packet, make_service_cfg, make_stream_cfg
from pydantic import BaseModel

from cv_stream_base.config import AppSettings, RuleBindingConfig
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
from cv_stream_base.inference import InferenceClient, InferenceServiceRegistry, InferenceSpec
from cv_stream_base.mock_rtsp import cli as mock_cli
from cv_stream_base.mock_rtsp.publisher import SyntheticRtspFeeder, VideoFileRtspFeeder
from cv_stream_base.rules import RuleSpec
from cv_stream_base.rules.models import FrameInferenceSnapshot


def test_rtsp_stream_uses_timeout_option_and_slice_threads() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    opts = stream._build_av_options()
    assert "timeout" in opts and "stimeout" not in opts and opts["timeout"] == "5000000"

    fake_vs = SimpleNamespace(thread_type="AUTO")
    fake_container = MagicMock()
    fake_container.streams.video = [fake_vs]
    fake_container.demux.side_effect = lambda _vs: (stream._stop_event.set(), [])[1]

    with patch("cv_stream_base.core.ingest.rtsp_stream.av.open", return_value=fake_container):
        stream.start()
        if stream._thread is not None:
            stream._thread.join(timeout=2.0)
        stream.stop()

    assert fake_vs.thread_type == "SLICE"


def test_rtsp_stream_stop_timeout_does_not_wedge_restart_or_overwrite_state() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    entered_open, release_open = threading.Event(), threading.Event()

    def _slow_open(*_args: Any, **_kwargs: Any) -> Any:
        entered_open.set()
        release_open.wait(timeout=2.0)
        raise RuntimeError("late failure")

    with patch("cv_stream_base.core.ingest.rtsp_stream.av.open", side_effect=_slow_open):
        stream.start()
        assert entered_open.wait(timeout=1.0)
        stream.stop(timeout=0.05)
        assert stream._thread is None and stream.get_metrics()["state"] == StreamState.STOPPED.value

        release_open.set()
        time.sleep(0.05)
        assert stream.get_metrics()["state"] == StreamState.STOPPED.value


def test_rtsp_stream_stop_checked_immediately_after_av_open() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    fake_vs = SimpleNamespace(thread_type="AUTO")
    fake_container = MagicMock()
    fake_container.streams.video = [fake_vs]

    with patch(
        "cv_stream_base.core.ingest.rtsp_stream.av.open",
        side_effect=lambda *_a, **_kw: (stream._stop_event.set(), fake_container)[1],
    ):
        stream.start()
        if stream._thread is not None:
            stream._thread.join(timeout=2.0)

    fake_container.demux.assert_not_called()
    assert fake_vs.thread_type == "AUTO"


def test_rtsp_stream_concurrent_consumers_with_last_frame_id() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/live/cam1", stream_id="cam1")
    pkt1 = make_frame_packet("cam1", frame_id=1, width=16, height=16, capture_ts=time.time())
    pkt2 = make_frame_packet("cam1", frame_id=2, width=16, height=16, capture_ts=time.time())
    stream._publish_slot(pkt1)
    assert stream.get_latest_frame(timeout=0.1, only_new=True, last_frame_id=0) is pkt1
    assert stream.get_latest_frame(timeout=0.1, only_new=True, last_frame_id=0) is pkt1
    assert stream.get_latest_frame(timeout=0.02, only_new=True, last_frame_id=1) is None
    stream._publish_slot(pkt2)
    assert stream.get_latest_frame(timeout=0.1, only_new=True, last_frame_id=1) is pkt2


@pytest.mark.parametrize("mode", [AspectMode.KEEP, AspectMode.STRETCH, AspectMode.LETTERBOX, AspectMode.CENTER_CROP])
def test_transform_frame_preserves_single_channel_3d_shape(mode: AspectMode) -> None:
    out = transform_frame(np.zeros((100, 200, 1), dtype=np.uint8), width=80, height=80, aspect_mode=mode)
    assert out.ndim == 3 and out.shape[2] == 1


def test_write_all_handles_partial_writes_and_zero_bytes() -> None:
    class _PartialPipe(io.RawIOBase):
        def __init__(self, chunks: list[int]) -> None:
            self._chunks, self.buf = chunks, bytearray()

        def write(self, b: Any) -> int:
            n = self._chunks.pop(0)
            if n > 0:
                self.buf.extend(bytes(b)[:n])
            return n

    pipe = _PartialPipe([3, 4, 3])
    _write_all(pipe, b"0123456789")
    assert bytes(pipe.buf) == b"0123456789"

    with pytest.raises(BrokenPipeError):
        _write_all(_PartialPipe([0]), b"abc")


def test_video_publisher_command_options_and_terminate_order() -> None:
    pub = VideoPublisher("cam1").set_encoder("h264_videotoolbox")
    with pub._metrics_lock:
        pub._metrics.encoder = "h264_videotoolbox"
    cmd_vt = pub.build_ffmpeg_command()
    assert "-timeout" in cmd_vt and "-rw_timeout" not in cmd_vt and "-bf" in cmd_vt and "0" in cmd_vt

    with pub._metrics_lock:
        pub._metrics.encoder = "h264_qsv"
    cmd_qsv = pub.build_ffmpeg_command()
    assert "-preset" in cmd_qsv and "veryfast" in cmd_qsv and "-bf" in cmd_qsv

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
    assert events.index("terminate") < events.index("stdin_close") and "stderr_close" not in events


def test_detect_best_h264_encoder_per_candidate_timeout_and_no_poison_cache() -> None:
    _DETECTED_ENCODER_CACHE.clear()
    fake_bin = "/tmp/fake_ffmpeg_r3_test"

    def _fake_run(cmd: list[str], **_kwargs: Any) -> Any:
        if "-encoders" in cmd:
            return SimpleNamespace(stdout=" V..... h264_nvenc\n V..... h264_qsv\n", returncode=0)
        if cmd[cmd.index("-c:v") + 1] == "h264_nvenc":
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


def test_renderer_z_order_bgra_gray_non_uint8_and_tiny_frame() -> None:
    class _CoverLayer:
        def draw(self, canvas: np.ndarray, packet: FramePacket, result: AlgoResult, *, stream_name: str = "") -> None:
            canvas[:] = (255, 0, 0) if canvas.ndim == 3 and canvas.shape[2] == 3 else 128

    pkt = make_frame_packet("cam1", width=160, height=120, capture_ts=time.time())
    res = AlgoResult(
        detections=[Detection(label="person", display_label="人员\n告警", score=0.95, bbox=(10, 60, 80, 110))],
        inference_ms=5.0,
    )
    out = FrameRenderer(layers=[BBoxLayer(), _CoverLayer(), HudLayer()]).render(pkt, res, stream_name="测试")
    assert np.all(out[50:, :] == np.array([255, 0, 0], dtype=np.uint8))

    for arr in (
        np.zeros((80, 120, 4), dtype=np.uint8),
        np.zeros((80, 120, 1), dtype=np.uint8),
        np.zeros((80, 120, 3), dtype=np.float32),
        np.zeros((3, 120, 3), dtype=np.uint8),
    ):
        p = FramePacket(image=arr, stream_id="cam1", frame_id=1, capture_ts=time.time())
        assert FrameRenderer().render(p, res, stream_name="测试").shape[:2] == arr.shape[:2]


def test_stream_pipeline_restartable_rule_isolation_and_capture_ts(make_hub: Callable[..., LogHub]) -> None:
    hub = make_hub()
    cfg = make_stream_cfg(
        "cam_r3", name="Cam R3", rtsp_url="rtsp://127.0.0.1:8554/live/cam_r3", inference_service_id="svc1"
    )
    client: Any = MagicMock()
    client.process.return_value = AlgoResult(detections=[], inference_ms=1.0)
    captured_wall, captured_mono = 1700000000.5, 12345.67
    pkt = make_frame_packet(
        "cam_r3", width=32, height=32, capture_ts=captured_wall, extra={"capture_mono_ts": captured_mono}
    )

    seen_snapshots: list[FrameInferenceSnapshot] = []
    good_alert_dispatched = threading.Event()

    class _GoodRule:
        def evaluate(self, snap: FrameInferenceSnapshot) -> list[AlgoAlert]:
            seen_snapshots.append(snap)
            return [AlgoAlert(level="INFO", message="ok1"), AlgoAlert(level="INFO", message="ok2")]

        def reset(self) -> None:
            pass

    coordinator = MagicMock()
    pipeline = StreamPipeline(
        cfg,
        inference_client=client,
        mediamtx=AppSettings().mediamtx,
        ffmpeg_bin="ffmpeg",
        log_hub=hub,
        rules=[FailingRule("rule 1 boom"), _GoodRule()],  # type: ignore[list-item]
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
        patch.object(RtspStream, "start"),
        patch.object(RtspStream, "stop"),
        patch.object(RtspStream, "get_latest_frame", side_effect=_get_frame),
    ):
        pipeline.start()
        assert good_alert_dispatched.wait(timeout=2.0)
        pipeline.stop()
        client.close.assert_not_called()

        good_alert_dispatched.clear()
        pipeline.start()
        assert good_alert_dispatched.wait(timeout=2.0)
        pipeline.stop()

    assert len(seen_snapshots) >= 2
    assert seen_snapshots[0].wall_ts == captured_wall and seen_snapshots[0].mono_ts == captured_mono
    assert coordinator.publish.call_count >= 2


def test_preserve_masked_password_ipv6_empty_user_and_at_in_path() -> None:
    assert (
        _preserve_masked_password("rtsp://admin:***@[::1]:8554/s2", "rtsp://admin:sec@ret@[::1]:554/s1")
        == "rtsp://admin:sec@ret@[::1]:8554/s2"
    )
    assert (
        _preserve_masked_password("rtsp://:***@10.0.0.1/s2", "rtsp://:mysecret@10.0.0.1/s1")
        == "rtsp://:mysecret@10.0.0.1/s2"
    )
    assert (
        _preserve_masked_password("rtsp://admin:***@10.0.0.1/p@th?q=@1", "rtsp://admin:pw@10.0.0.1/s1")
        == "rtsp://admin:pw@10.0.0.1/p@th?q=@1"
    )


def test_manager_multi_rule_compat_restart_disabled_import_and_probe(make_hub: Callable[..., LogHub]) -> None:
    hub = make_hub()
    svc_img = make_service_cfg("svc_img", name="Img", driver="http_image", endpoint="http://x")

    class _EmptyParams(BaseModel):
        pass

    class _DummyClient:
        def process(self, packet: FramePacket) -> AlgoResult:
            return AlgoResult(detections=[], inference_ms=0.0)

        def close(self) -> None:
            pass

    def _mock_factory(_params: dict[str, Any]) -> InferenceClient:
        return _DummyClient()

    inf_specs = {
        "http_image": InferenceSpec(
            name="http_image",
            output_mode="image",
            label_key="inf.http_image.label",
            description_key="inf.http_image.desc",
            params_model=_EmptyParams,
            factory=_mock_factory,
        )
    }
    registry = InferenceServiceRegistry(driver_factories={"http_image": _mock_factory}, driver_specs=inf_specs)
    registry.configure([svc_img])

    coordinator = MagicMock()
    coordinator.list_rules.return_value = [
        {"rule_id": "mr1", "rule": "json_only_multi", "enabled": True, "stream_ids": ["cam1"]}
    ]

    def _rule_spec(
        name: str,
        scope: Literal["single", "multi"],
        modes: tuple[Literal["json", "image"], ...],
        key: str,
    ) -> RuleSpec:
        return RuleSpec(
            name=name,
            scope=scope,
            supported_modes=modes,
            label_key=f"{key}.label",
            description_key=f"{key}.desc",
            params_model=_EmptyParams,
            factory=lambda _p: MagicMock(),
        )

    multi_specs = {"json_only_multi": _rule_spec("json_only_multi", "multi", ("json",), "rule.multi.zone_linkage")}
    single_specs = {"noop": _rule_spec("noop", "single", ("json", "image"), "rule.single.person_alert")}
    manager = PipelineManager(
        AppSettings(inference_services=[svc_img]),
        hub,
        registry,
        inference_specs=inf_specs,
        single_rule_specs=single_specs,
        multi_rule_specs=multi_specs,
        rule_coordinator=coordinator,
    )

    cam1 = make_stream_cfg(
        "cam1",
        name="Cam1",
        rtsp_url="rtsp://127.0.0.1:8554/cam1",
        enabled=False,
        inference_service_id="svc_img",
        rules=[RuleBindingConfig(rule="noop")],
    )
    with pytest.raises(ValueError):
        manager.upsert_stream(cam1)

    coordinator.list_rules.return_value = []
    manager.upsert_stream(cam1)
    with pytest.raises(ValueError, match="disabled"):
        manager.restart_stream("cam1")

    with pytest.raises(ValueError, match="Duplicate"):
        manager.import_streams([cam1, cam1], replace=True)

    cam2 = cam1.model_copy(update={"stream_id": "cam2", "name": "Cam2"})
    with (
        patch.object(manager, "upsert_stream", side_effect=RuntimeError("mid-import fail")),
        pytest.raises(RuntimeError, match="mid-import fail"),
    ):
        manager.import_streams([cam2], replace=True)
    assert manager.get_stream_config("cam1") is not None

    fake_vs = SimpleNamespace(width=640, height=480, average_rate=25, codec_context=SimpleNamespace(name="h264"))
    fake_container = MagicMock()
    fake_container.streams.video = [fake_vs]
    fake_container.decode.return_value = []

    with patch("cv_stream_base.core.pipeline.manager.av.open", return_value=fake_container) as mock_open:
        res = manager.probe_rtsp("rtsp://127.0.0.1:8554/cam1")
        assert res["ok"] is False
        passed_opts = mock_open.call_args.kwargs["options"]
        assert "timeout" in passed_opts and "stimeout" not in passed_opts


def test_mock_rtsp_drop_validation_and_cli_checks(tmp_path: Path, capsys: Any) -> None:
    with pytest.raises(ValueError, match="drop_every_sec"):
        VideoFileRtspFeeder(tmp_path / "a.mp4", rtsp_url="rtsp://127.0.0.1:8554/a", drop_every_sec=-1.0)
    with pytest.raises(ValueError, match="drop_duration_sec"):
        SyntheticRtspFeeder("s1", rtsp_url="rtsp://127.0.0.1:8554/s1", drop_duration_sec=float("nan"))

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
    assert "not a regular file" in err_out and "--fps has no effect" in err_out
    fake_feeder.stop.assert_called_once()
