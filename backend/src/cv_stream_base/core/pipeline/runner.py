from __future__ import annotations

import contextlib
import threading
import time
import uuid
from typing import Any

from cv_stream_base.config import MediaMtxConfig, StreamItemConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import RtspStream
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.pipeline.models import AlgorithmAdapter
from cv_stream_base.core.pipeline.renderer import FrameRenderer
from cv_stream_base.core.publish import VideoPublisher


class StreamPipeline:
    """
    单路摄像头的三段异步解耦处理管线：
      阶段1（RtspStream 拉流线程）-> 阶段2（算法调用 + 画框线程）-> 阶段3（FFmpeg 推流线程）
    """

    def __init__(
        self,
        config: StreamItemConfig,
        *,
        adapter: AlgorithmAdapter,
        mediamtx: MediaMtxConfig,
        ffmpeg_bin: str,
        log_hub: LogHub,
        heartbeat_interval_sec: float = 30.0,
    ) -> None:
        self.config = config
        self.stream_id = config.stream_id
        self.name = config.name
        self._adapter = adapter
        self._log_hub = log_hub
        self._log = log_hub.get_logger("pipeline", stream_id=self.stream_id)
        self._renderer = FrameRenderer(show_hud=True)
        self._heartbeat_interval = heartbeat_interval_sec

        # 1) 装配阶段1：按流配置初始化 RTSP 拉流器
        self.ingest = (
            RtspStream(config.rtsp_url, stream_id=config.stream_id, name=config.name, log_hub=log_hub)
            .set_fps(config.target_fps)
            .set_resolution(config.width, config.height)
            .set_aspect_mode(config.aspect_mode)
            .set_transport(config.transport)
            .set_read_timeout(config.read_timeout_sec)
            .set_reconnect(
                max_retries=config.reconnect.max_retries,
                base_delay=config.reconnect.base_delay_sec,
                max_delay=config.reconnect.max_delay_sec,
                backoff=config.reconnect.backoff_factor,
            )
        )

        # 2) 装配阶段3：开启推流时初始化 FFmpeg 推流器，并启用连接中占位帧保活
        self.publisher: VideoPublisher | None = None
        if config.publish_enabled:
            self.publisher = (
                VideoPublisher(
                    stream_id=config.stream_id,
                    name=config.name,
                    mediamtx_rtsp_base=mediamtx.rtsp_publish_base,
                    webrtc_public_base=mediamtx.webrtc_public_base,
                    hls_public_base=mediamtx.hls_public_base,
                    rtsp_public_base=mediamtx.rtsp_public_base,
                    ffmpeg_bin=ffmpeg_bin,
                    log_hub=log_hub,
                )
                .set_fps(config.publish_fps)
                .set_resolution(config.publish_width, config.publish_height)
                .set_bitrate(config.publish_bitrate)
                .set_encoder(config.publish_encoder)
                .set_keepalive(True, placeholder_text=f"{config.stream_id}: Connecting...")
            )

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._processed_frames = 0
        self._algo_errors = 0
        self._avg_algo_ms = 0.0
        self._started_at: float | None = None

        # 3) 向 LogHub 注册实时指标回调，供监控接口与异常诊断快照采集运行态
        self._log_hub.register_stream(
            self.stream_id,
            name=self.name,
            metrics_provider=self.get_metrics,
        )

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._started_at = time.time()
        self.ingest.start()
        if self.publisher:
            self.publisher.start()

        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"pipeline-{self.stream_id}",
            daemon=True,
        )
        self._thread.start()
        self._log.breadcrumb("pipeline_started", adapter=self.config.adapter)

    def stop(self) -> None:
        # 1) 置位停止事件并先停拉流器，立即解除 _run_loop 在 get_latest_frame() 上的等待
        self._stop_event.set()
        self.ingest.stop()
        # 2) 等待算法处理线程退出后，再依次停止推流器、释放算法资源并注销指标回调
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        if self.publisher:
            self.publisher.stop()
        with contextlib.suppress(Exception):
            self._adapter.close()
        self._log_hub.unregister_stream(self.stream_id)
        self._log.breadcrumb("pipeline_stopped")

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_play_urls(self) -> dict[str, str]:
        return self.publisher.get_play_urls() if self.publisher else {}

    def get_metrics(self) -> dict[str, Any]:
        return {
            "stream_id": self.stream_id,
            "name": self.name,
            "adapter": self.config.adapter,
            "running": self.is_running(),
            "processed_frames": self._processed_frames,
            "algo_errors": self._algo_errors,
            "avg_algo_ms": round(self._avg_algo_ms, 2),
            "ingest": self.ingest.get_metrics(),
            "publish": self.publisher.get_metrics() if self.publisher else None,
        }

    def _run_loop(self) -> None:
        last_heartbeat = time.monotonic()
        frames_since_heartbeat = 0

        while not self._stop_event.is_set():
            # 1) 阻塞等待拉流侧产出新帧（only_new=True 防止算法对同一帧重复推理）
            packet = self.ingest.get_latest_frame(timeout=0.5, only_new=True)
            if packet is None:
                continue

            # 2) 分配单帧 trace_id 并执行算法推理，使用指数滑动平均（EMA）平滑统计耗时
            trace_id = uuid.uuid4().hex[:10]
            t0 = time.perf_counter()
            try:
                result = self._adapter.process(packet)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if result.inference_ms <= 0:
                    result.inference_ms = elapsed_ms

                self._processed_frames += 1
                frames_since_heartbeat += 1
                self._avg_algo_ms = (
                    elapsed_ms
                    if self._avg_algo_ms == 0.0
                    else self._avg_algo_ms * 0.9 + elapsed_ms * 0.1
                )

                # 3) 将算法产出的业务告警按级别路由至现场操作员日志框（支持结构化 message_key 与裸文本兼容）
                for alert in result.alerts:
                    if alert.level == "ERROR":
                        self._log.biz_error(
                            alert.message,
                            message_key=alert.message_key,
                            message_params=alert.message_params,
                            context=alert.detail,
                            frame_id=packet.frame_id,
                            trace_id=trace_id,
                        )
                    elif alert.level == "WARNING":
                        self._log.biz_warning(
                            alert.message,
                            message_key=alert.message_key,
                            message_params=alert.message_params,
                            context=alert.detail,
                            frame_id=packet.frame_id,
                            trace_id=trace_id,
                        )
                    else:
                        self._log.biz_info(
                            alert.message,
                            message_key=alert.message_key,
                            message_params=alert.message_params,
                            context=alert.detail,
                            frame_id=packet.frame_id,
                            trace_id=trace_id,
                        )

                # 4) 渲染检测框与 HUD 状态条，并以非阻塞单槽方式喂给推流器
                rendered = self._renderer.render(packet, result, stream_name=self.name)
                if self.publisher:
                    self.publisher.push(rendered)

            except Exception as exc:
                # 5) 算法异常隔离与降级：记录错误但不中断管线，透传原始画面保障现场监控不黑屏
                self._algo_errors += 1
                self._log.breadcrumb("algo_error", frame_id=packet.frame_id, error=type(exc).__name__)
                self._log.biz_error(
                    message_key="log.biz.pipeline_algo_error",
                    message_params={"name": self.name},
                    code=ErrorCode.ALGO_RUNTIME_ERROR,
                    dev_msg=t("log.dev.pipeline_algo_error"),
                    context={"adapter": self.config.adapter, "frame_id": packet.frame_id},
                    exc=exc,
                    frame_id=packet.frame_id,
                    trace_id=trace_id,
                )
                if self.publisher:
                    self.publisher.push(packet.image)

            # 6) 定时发送业务心跳摘要，让现场人员确认管线健康且不刷屏
            now = time.monotonic()
            if self._heartbeat_interval > 0 and (now - last_heartbeat) >= self._heartbeat_interval:
                self._log.biz_info(
                    message_key="log.biz.pipeline_heartbeat",
                    message_params={
                        "name": self.name,
                        "window_sec": int(now - last_heartbeat),
                        "frames": frames_since_heartbeat,
                        "avg_ms": f"{self._avg_algo_ms:.0f}",
                    },
                    context={
                        "frames_interval": frames_since_heartbeat,
                        "avg_algo_ms": round(self._avg_algo_ms, 2),
                    },
                )
                last_heartbeat = now
                frames_since_heartbeat = 0
