from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from av import VideoFrame
from av.error import InvalidDataError
from conftest import FailingRule, make_frame_packet, make_service_cfg, make_stream_cfg
from pydantic import BaseModel

from cv_stream_base.config import AppSettings, MediaMtxConfig
from cv_stream_base.core.ingest import AspectMode, FramePacket, RtspStream, transform_frame
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.manager import PipelineManager, _preserve_masked_password
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.core.pipeline.renderer import (
    _FONT_CANDIDATES,
    BBoxLayer,
    FrameRenderer,
    HudLayer,
    _draw_unicode_batch,
)
from cv_stream_base.core.pipeline.runner import StreamPipeline
from cv_stream_base.core.publish import video_publisher as vp_mod
from cv_stream_base.core.publish.video_publisher import VideoPublisher, detect_best_h264_encoder
from cv_stream_base.inference import InferenceServiceRegistry, InferenceSpec
from cv_stream_base.mock_rtsp import cli as mock_cli
from cv_stream_base.mock_rtsp.publisher import SyntheticRtspFeeder, VideoFileRtspFeeder
from cv_stream_base.rules import RuleCoordinator, RuleSpec


def _media_settings() -> AppSettings:
    return AppSettings(
        mediamtx=MediaMtxConfig(),
        inference_services=[
            make_service_cfg(
                "svc_json", name="JSON Service", driver="http_json", endpoint="http://127.0.0.1:19999/infer"
            ),
            make_service_cfg(
                "svc_img", name="Image Service", driver="http_image", endpoint="http://127.0.0.1:19999/render"
            ),
        ],
    )


def _mock_registry(settings: AppSettings) -> InferenceServiceRegistry:
    reg = InferenceServiceRegistry(driver_factories={"http_json": MagicMock(), "http_image": MagicMock()})
    reg.configure(settings.inference_services)
    return reg


def test_rtsp_stream_config_validation_and_rtsps_options() -> None:
    stream = RtspStream("rtsps://admin:pass@10.0.0.2:322/stream1", stream_id="cam_tls")
    for bad in (0, -1, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            stream.set_fps(bad)
        with pytest.raises(ValueError):
            stream.set_read_timeout(bad)
    for w, h in ((0, 480), (640, -1)):
        with pytest.raises(ValueError):
            stream.set_resolution(w, h)
    with pytest.raises(ValueError):
        stream.set_aspect_ratio(0, 9)

    opts = stream._build_av_options()
    assert opts["rtsp_transport"] == "tcp" and "timeout" in opts


def test_rtsp_stream_get_latest_frame_returns_none_when_stopped() -> None:
    stream = RtspStream("rtsp://127.0.0.1:8554/test", stream_id="cam_stop")
    stream._latest_packet = make_frame_packet("cam_stop", width=10, height=10)
    stream._stop_event.set()
    assert stream.get_latest_frame(timeout=0.05, only_new=True) is None


def test_rtsp_stream_skips_single_corrupt_packet_and_sanitizes_errors() -> None:
    stream = RtspStream("rtsp://admin:supersecret@10.0.0.5:554/cam", stream_id="cam_err")
    stream.set_reconnect(max_retries=0, base_delay=0.1, max_delay=1.0, backoff=2.0)

    def _to_ndarray(**_kwargs: Any) -> np.ndarray:
        stream._stop_event.set()
        return np.zeros((16, 16, 3), dtype=np.uint8)

    good_frame = MagicMock(spec=VideoFrame)
    good_frame.to_ndarray.side_effect = _to_ndarray
    bad_pkt, good_pkt = MagicMock(), MagicMock()
    bad_pkt.decode.side_effect = InvalidDataError(1, "corrupt packet")
    good_pkt.decode.return_value = [good_frame]

    container = MagicMock()
    container.streams.video = [MagicMock()]
    container.demux.return_value = [bad_pkt, good_pkt]

    with patch("cv_stream_base.core.ingest.rtsp_stream.av.open", return_value=container):
        stream._run_loop()

    assert stream.get_metrics()["total_emitted_frames"] == 1
    assert stream.get_metrics()["reconnect_count"] == 0


def test_rtsp_stream_backoff_overflow_and_error_sanitization() -> None:
    stream = RtspStream("rtsp://admin:mysecret@10.0.0.5:554/cam", stream_id="cam_ovf")
    stream.set_reconnect(max_retries=1, base_delay=1.0, max_delay=5.0, backoff=10.0)

    with patch(
        "cv_stream_base.core.ingest.rtsp_stream.av.open",
        side_effect=RuntimeError("failed rtsp://admin:mysecret@10.0.0.5:554/cam"),
    ):
        stream._run_loop()

    err = stream.get_metrics()["last_error"] or ""
    assert "mysecret" not in err and "***" in err


def test_transforms_validation_and_channels_and_tiny_keep() -> None:
    for arr, kw in (
        (np.zeros((0, 10, 3), dtype=np.uint8), {"width": 10, "height": 10}),
        (np.zeros((10, 10, 3), dtype=np.uint8), {"width": 0, "height": 10}),
        (np.zeros((10, 10, 3), dtype=np.uint8), {"aspect_ratio": (16, 0)}),
    ):
        with pytest.raises(ValueError):
            transform_frame(arr, **kw)  # type: ignore[arg-type]

    assert transform_frame(
        np.zeros((20, 40), dtype=np.uint8), width=30, height=30, aspect_mode=AspectMode.LETTERBOX
    ).shape == (30, 30)
    assert transform_frame(
        np.zeros((20, 40, 4), dtype=np.uint8), width=30, height=30, aspect_mode=AspectMode.LETTERBOX
    ).shape == (30, 30, 4)

    tiny_keep = transform_frame(np.zeros((100, 200, 3), dtype=np.uint8), width=1, height=1, aspect_mode=AspectMode.KEEP)
    assert tiny_keep.shape[1] <= 1 and tiny_keep.shape[0] <= 1


def test_video_publisher_validation_and_push_normalization() -> None:
    pub = VideoPublisher("cam_pub", mediamtx_rtsp_base="rtsp://user:secret@127.0.0.1:8554")
    with pytest.raises(ValueError):
        pub.set_fps(float("nan"))
    with pytest.raises(ValueError):
        pub.set_resolution(0, 720)
    with pytest.raises(ValueError):
        pub.set_bitrate("invalid")
    with pytest.raises(ValueError):
        pub.set_encoder("unknown_enc")

    assert "-timeout" in pub.build_ffmpeg_command()
    assert pub.push(np.zeros((0, 0, 3), dtype=np.uint8)) is False
    assert pub.push(np.zeros((10, 10, 2), dtype=np.uint8)) is False
    assert pub.push(np.zeros((10, 10), dtype=np.uint8)) is True
    assert pub.push(np.zeros((10, 10, 4), dtype=np.float32)) is True


def test_video_publisher_terminate_reaps_killed_process() -> None:
    pub = VideoPublisher("cam_reap")
    proc = MagicMock(stdin=MagicMock(), stderr=MagicMock())
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 3.0), None]
    pub._proc = proc

    pub._terminate_process()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2
    proc.stderr.close.assert_called_once()


def test_detect_encoder_does_not_cache_timeout_and_exact_token(tmp_path: Path) -> None:
    fake_bin = str(tmp_path / "ffmpeg_fake")
    vp_mod._DETECTED_ENCODER_CACHE.clear()
    with (
        patch.object(vp_mod, "resolve_ffmpeg_binary", return_value=fake_bin),
        patch(
            "cv_stream_base.core.publish.video_publisher.subprocess.run", side_effect=subprocess.TimeoutExpired("ff", 5)
        ),
    ):
        assert detect_best_h264_encoder(fake_bin) == "libx264"
        assert fake_bin not in vp_mod._DETECTED_ENCODER_CACHE

    assert vp_mod._has_encoder_token(" V..... h264_nvenc_extra   fake\n", "h264_nvenc") is False
    assert vp_mod._has_encoder_token(" V..... h264_nvenc         NVIDIA\n", "h264_nvenc") is True


def test_renderer_skips_invalid_bboxes_and_handles_gray_bgra() -> None:
    assert "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf" not in _FONT_CANDIDATES

    det_nan = Detection(label="bad", display_label="bad", score=0.9, bbox=(0, 0, 10, 10))
    det_nan.bbox = (float("nan"), 0, 10, 10)  # type: ignore[assignment]
    det_inv = Detection(label="inv", display_label="inv", score=0.8, bbox=(50, 50, 10, 10))
    det_ok = Detection(label="ok", display_label="ok", score=0.95, bbox=(5, 5, 40, 40))

    result = AlgoResult(detections=[det_nan, det_inv, det_ok], inference_ms=5.0)
    packet = make_frame_packet("cam_r")
    assert FrameRenderer(show_hud=True).render(packet, result, stream_name="cam_r").shape == (64, 64, 3)

    for canvas in (np.zeros((64, 128), dtype=np.uint8), np.zeros((64, 128, 4), dtype=np.uint8)):
        HudLayer(font_size=24).draw(canvas, packet, result, stream_name="cam_r")
    BBoxLayer().draw(np.zeros((64, 128), dtype=np.uint8), packet, result)
    _draw_unicode_batch(np.zeros((64, 128, 4), dtype=np.uint8), [(10, 10, "测试", (40, 50, 235), 16, True)])


def test_pipeline_registers_on_start_and_isolates_rule_errors() -> None:
    log_hub = LogHub()
    cfg = make_stream_cfg("cam_pipe", inference_service_id="svc_json")
    client: Any = MagicMock()
    client.process.return_value = AlgoResult(detections=[], inference_ms=2.0)

    pipeline = StreamPipeline(
        cfg,
        inference_client=client,
        mediamtx=MediaMtxConfig(),
        ffmpeg_bin="ffmpeg",
        log_hub=log_hub,
        rules=[FailingRule("rule exploded")],  # type: ignore[list-item]
        heartbeat_interval_sec=0.05,
    )
    assert log_hub._collect_metrics("cam_pipe") == {}

    mock_pub = MagicMock()
    mock_pub.start.side_effect = RuntimeError("pub boom")
    pipeline.publisher = mock_pub
    with patch.object(RtspStream, "start"), patch.object(RtspStream, "stop") as mock_ingest_stop:
        with pytest.raises(RuntimeError, match="pub boom"):
            pipeline.start()
        mock_ingest_stop.assert_called_once()
    pipeline.publisher = None

    pkt = make_frame_packet("cam_pipe", width=32, height=32)
    calls, can_stop = 0, threading.Event()

    def _fake_get(*_args: object, **_kwargs: object) -> FramePacket | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            return pkt
        can_stop.wait(timeout=2.0)
        pipeline._stop_event.set()
        return None

    with (
        patch.object(RtspStream, "start"),
        patch.object(RtspStream, "stop"),
        patch.object(RtspStream, "get_latest_frame", side_effect=_fake_get),
    ):
        pipeline.start()
        th = pipeline._thread
        assert log_hub._collect_metrics("cam_pipe") != {}
        can_stop.set()
        if th is not None:
            th.join(timeout=2.0)
        pipeline.stop()

    assert pipeline.get_metrics()["algo_errors"] == 0
    assert log_hub._collect_metrics("cam_pipe") == {}


def test_preserve_masked_password_port_path_and_at_in_password() -> None:
    old = "rtsp://admin:p@ss@10.0.0.1:554/stream1"
    edited = "rtsp://admin:***@10.0.0.1:8554/stream2"
    assert _preserve_masked_password(edited, old) == "rtsp://admin:p@ss@10.0.0.1:8554/stream2"
    other = "rtsp://admin:***@10.0.0.9:554/stream1"
    assert _preserve_masked_password(other, old) == other


def test_manager_probe_rtsp_sanitizes_and_resolves_masked_password() -> None:
    settings = _media_settings()
    mgr = PipelineManager(settings, LogHub(), _mock_registry(settings))
    mgr._configs["cam_m"] = make_stream_cfg(
        "cam_m", rtsp_url="rtsp://admin:secret123@10.0.0.2:554/live", inference_service_id="svc_json"
    )

    with patch(
        "cv_stream_base.core.pipeline.manager.av.open",
        side_effect=RuntimeError("rtsp://admin:secret123@10.0.0.2:554/live failed"),
    ) as m_open:
        res = mgr.probe_rtsp("rtsp://admin:***@10.0.0.2:554/live", stream_id="cam_m", timeout_sec=999.0)
        assert res["ok"] is False and "secret123" not in res["error"]
        assert m_open.call_args.args[0] == "rtsp://admin:secret123@10.0.0.2:554/live"
        assert m_open.call_args.kwargs["timeout"] == (30.0, 30.0)


def test_manager_import_replace_validates_before_delete_and_multi_rule_mode_check() -> None:
    settings = _media_settings()

    class _EmptyParams(BaseModel):
        pass

    specs: dict[str, InferenceSpec] = {
        "http_json": InferenceSpec(
            name="http_json",
            output_mode="json",
            label_key="inf.http_json.label",
            description_key="inf.http_json.desc",
            params_model=_EmptyParams,
            factory=MagicMock(),
        ),
        "http_image": InferenceSpec(
            name="http_image",
            output_mode="image",
            label_key="inf.http_image.label",
            description_key="inf.http_image.desc",
            params_model=_EmptyParams,
            factory=MagicMock(),
        ),
    }
    multi_specs: dict[str, RuleSpec] = {"pair_rule": SimpleNamespace(supported_modes=("json",))}  # type: ignore[dict-item]
    coord = RuleCoordinator(multi_rule_specs=multi_specs)
    coord._rules["mr1"] = SimpleNamespace(  # type: ignore[assignment]
        config=SimpleNamespace(model_dump=lambda: {"rule": "pair_rule", "enabled": True, "stream_ids": ["cam_keep"]})
    )
    mgr = PipelineManager(
        settings,
        LogHub(),
        _mock_registry(settings),
        inference_specs=specs,
        multi_rule_specs=multi_specs,
        rule_coordinator=coord,
    )
    mgr._configs["cam_keep"] = make_stream_cfg("cam_keep", inference_service_id="svc_json")

    bad_item = make_stream_cfg("cam_bad", rtsp_url="rtsp://127.0.0.1/bad", inference_service_id="nonexistent_svc")
    with pytest.raises(ValueError):
        mgr.import_streams([bad_item], replace=True)
    assert "cam_keep" in mgr._configs

    with pytest.raises(ValueError):
        mgr.validate_services_update(
            [
                make_service_cfg(
                    "svc_json", name="Changed", driver="http_image", endpoint="http://127.0.0.1:19999/render"
                )
            ]
        )


def test_manager_stop_stream_pops_pipeline_and_start_all_isolates_errors() -> None:
    settings = _media_settings()
    settings.streams = [
        make_stream_cfg("s1", inference_service_id="svc_json"),
        make_stream_cfg("s2", inference_service_id="svc_json"),
    ]
    mgr = PipelineManager(settings, LogHub(), _mock_registry(settings))

    with patch.object(mgr, "add_and_start", side_effect=[RuntimeError("bad s1"), MagicMock()]) as m_add:
        mgr.start_all()
        assert m_add.call_count == 2

    fake_pipe = MagicMock()
    mgr._pipelines["s2"] = fake_pipe
    assert mgr.stop_stream("s2") is True and "s2" not in mgr._pipelines
    fake_pipe.stop.assert_called_once()


def test_mock_rtsp_feeders_validation_and_cli_slug_dedup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vid = tmp_path / "-leading-dash.mp4"
    vid.write_bytes(b"")
    assert (
        f"file:{vid.resolve()}"
        in VideoFileRtspFeeder(vid, rtsp_url="rtsp://user:pass@127.0.0.1:8554/mock/a").build_command()
    )

    with pytest.raises(ValueError):
        VideoFileRtspFeeder(vid, rtsp_url="rtsp://127.0.0.1/x", fps=0)
    with pytest.raises(ValueError):
        SyntheticRtspFeeder("s", rtsp_url="rtsp://127.0.0.1/x", fps=float("nan"))

    synth = SyntheticRtspFeeder("s", rtsp_url="rtsp://127.0.0.1/x", width=641, height=481, fps=10.0)
    assert synth._width == 640 and synth._height == 480

    f1, f2 = tmp_path / "a" / "cam.mp4", tmp_path / "b" / "cam.mp4"
    for f in (f1, f2):
        f.parent.mkdir()
        f.write_bytes(b"")

    created_urls: list[str] = []

    class _FakeFeeder:
        def __init__(self, _path: Path, *, rtsp_url: str, **_kw: object) -> None:
            created_urls.append(rtsp_url)

        def start(self) -> None:
            raise KeyboardInterrupt()

        def stop(self) -> None:
            pass

    monkeypatch.setattr("cv_stream_base.mock_rtsp.cli.VideoFileRtspFeeder", _FakeFeeder)
    monkeypatch.setattr(sys, "argv", ["mock_rtsp", "--file", str(f1), "--file", str(f2)])
    with pytest.raises(KeyboardInterrupt):
        mock_cli.main()
    assert len(created_urls) == 2 and len(set(created_urls)) == 2
