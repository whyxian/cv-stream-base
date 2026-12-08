from __future__ import annotations

import contextlib
import re
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import av

from cv_stream_base.config import AppSettings, StreamItemConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import AspectMode, StreamState
from cv_stream_base.core.logging import ErrorCode, LogHub, sanitize_url
from cv_stream_base.core.pipeline.models import AlgorithmAdapter
from cv_stream_base.core.pipeline.runner import StreamPipeline
from cv_stream_base.core.publish import detect_best_h264_encoder

if TYPE_CHECKING:
    from cv_stream_base.core.storage import AppDatabase
    from cv_stream_base.inference import InferenceSpec
    from cv_stream_base.rules import RuleCoordinator, RuleSpec

InferenceFactory = Callable[[dict[str, Any]], AlgorithmAdapter]

_MASKED_CRED_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]+:)\*\*\*(@.+)$")
_REAL_CRED_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]+:)([^@\s]+)(@.+)$")


def _preserve_masked_password(incoming_url: str, existing_url: str | None) -> str:
    """前端编辑流配置时若未修改脱敏密码（仍为 ***），自动保留原 RTSP 密码。"""
    if not existing_url:
        return incoming_url
    m_in = _MASKED_CRED_RE.match(incoming_url)
    m_old = _REAL_CRED_RE.match(existing_url)
    if m_in and m_old and m_in.group(1) == m_old.group(1) and m_in.group(2) == m_old.group(3):
        return f"{m_old.group(1)}{m_old.group(2)}{m_old.group(3)}"
    return incoming_url


class PipelineManager:
    """所有摄像头处理管线的统一注册表、持久化配置与生命周期管理器。"""

    def __init__(
        self,
        settings: AppSettings,
        log_hub: LogHub,
        inference_factories: dict[str, InferenceFactory],
        *,
        db: AppDatabase | None = None,
        inference_specs: dict[str, InferenceSpec] | None = None,
        single_rule_specs: dict[str, RuleSpec] | None = None,
        multi_rule_specs: dict[str, RuleSpec] | None = None,
        rule_coordinator: RuleCoordinator | None = None,
    ) -> None:
        self._settings = settings
        self._log_hub = log_hub
        self._log = log_hub.get_logger("pipeline_manager")
        self._inference_factories = dict(inference_factories)
        self._inference_specs = dict(inference_specs or {})
        self._single_rule_specs = dict(single_rule_specs or {})
        self._multi_rule_specs = dict(multi_rule_specs or {})
        self._rule_coordinator = rule_coordinator
        self._db = db
        self._lock = threading.RLock()
        self._configs: dict[str, StreamItemConfig] = {}
        self._pipelines: dict[str, StreamPipeline] = {}

    def start_all(self) -> None:
        # 1) 启用 SQLite 时：空库先用 settings.yaml 播种，再以持久化数据库为准加载全量流列表
        if self._db is not None:
            seeded = self._db.seed_streams_if_empty(self._settings.streams)
            if seeded > 0:
                self._log.dev_info(t("log.dev.manager_seeded_streams"), count=seeded)
            items = self._db.list_streams()
        else:
            items = list(self._settings.streams)

        # 2) 登记全部流配置并仅拉起 enabled=True 的管线
        for item in items:
            with self._lock:
                self._configs[item.stream_id] = item
            if not item.enabled:
                self._log.dev_info(t("log.dev.manager_skip_disabled"), stream_id=item.stream_id)
                continue
            self.add_and_start(item)

    def _validate_stream_processing(
        self,
        item: StreamItemConfig,
        *,
        locale: str | None = None,
    ) -> StreamItemConfig:
        # 1) 校验推理客户端是否存在并执行 Pydantic 参数强校验
        if item.inference not in self._inference_factories:
            raise ValueError(
                t("api.stream.inference_not_found", locale=locale, inference=item.inference)
            )
        spec = self._inference_specs.get(item.inference)
        validated_inf_params = item.inference_params
        if spec is not None:
            validated_inf_params = spec.params_model.model_validate(item.inference_params).model_dump()

        # 2) 校验单流后处理规则链中的每条规则、输出模式兼容性及其参数
        validated_rules = []
        for binding in item.rules:
            rule_spec = self._single_rule_specs.get(binding.rule)
            if rule_spec is None:
                raise ValueError(t("api.rule.not_found", locale=locale, rule=binding.rule))
            if (
                binding.enabled
                and spec is not None
                and spec.output_mode not in rule_spec.supported_modes
            ):
                raise ValueError(
                    t(
                        "api.rule.incompatible_mode",
                        locale=locale,
                        rule=t(rule_spec.label_key, locale=locale),
                        mode=spec.output_mode,
                        supported="/".join(rule_spec.supported_modes),
                    )
                )
            validated_rule_params = rule_spec.params_model.model_validate(binding.params).model_dump()
            validated_rules.append(binding.model_copy(update={"params": validated_rule_params}))

        return item.model_copy(
            update={"inference_params": validated_inf_params, "rules": validated_rules}
        )

    def add_and_start(self, item: StreamItemConfig) -> StreamPipeline:
        with self._lock:
            # 1) 若同名管线已在运行，先彻底停止以避免重复拉流与推流通道冲突
            if item.stream_id in self._pipelines:
                self.stop_stream(item.stream_id)

            # 2) 实例化无状态推理客户端与有状态单流后处理规则链，装配并启动新管线
            factory = self._inference_factories.get(item.inference)
            if factory is None:
                msg = t("api.stream.inference_not_found", inference=item.inference)
                self._log.biz_error(
                    message_key="log.biz.pipeline_inference_missing",
                    message_params={"name": item.name, "inference": item.inference},
                    code=ErrorCode.PIPE_INIT_ERROR,
                    dev_msg=t("log.dev.manager_inference_missing"),
                    context={"stream_id": item.stream_id, "inference": item.inference},
                )
                raise KeyError(msg)

            inference_client = factory(item.inference_params)
            rule_instances = []
            for binding in item.rules:
                if not binding.enabled:
                    continue
                rule_spec = self._single_rule_specs.get(binding.rule)
                if rule_spec is not None:
                    rule_instances.append(rule_spec.factory(binding.params))

            pipeline = StreamPipeline(
                item,
                inference_client=inference_client,
                mediamtx=self._settings.mediamtx,
                ffmpeg_bin=self._settings.ffmpeg_bin,
                log_hub=self._log_hub,
                rules=rule_instances,
                rule_coordinator=self._rule_coordinator,
                db=self._db,
                heartbeat_interval_sec=self._settings.logging.biz.heartbeat_interval_sec,
            )
            self._configs[item.stream_id] = item
            self._pipelines[item.stream_id] = pipeline
            pipeline.start()
            return pipeline

    def upsert_stream(self, item: StreamItemConfig, *, locale: str | None = None) -> dict[str, Any]:
        """
        新增或热更新单路摄像头全量配置（支持失败自动回滚与密码保留）。
        """
        with self._lock:
            # 1) 快照旧配置与运行态，供后续热启动或写库失败时回滚
            old_cfg = self._configs.get(item.stream_id)
            was_running = (
                item.stream_id in self._pipelines and self._pipelines[item.stream_id].is_running()
            )

            # 2) 还原未改动的脱敏密码（***），并对推理参数与规则链执行 Pydantic 强校验
            resolved_url = _preserve_masked_password(item.rtsp_url, old_cfg.rtsp_url if old_cfg else None)
            candidate = self._validate_stream_processing(
                item.model_copy(update={"rtsp_url": resolved_url}),
                locale=locale,
            )

            # 3) 停止并移除旧管线，按新配置热启动并持久化到 SQLite
            if item.stream_id in self._pipelines:
                self.stop_stream(item.stream_id)
                self._pipelines.pop(item.stream_id, None)

            try:
                self._configs[candidate.stream_id] = candidate
                if candidate.enabled:
                    self.add_and_start(candidate)
                if self._db is not None:
                    self._db.upsert_stream(candidate)
            except Exception:
                # 4) 热更新失败自动回滚：恢复旧配置，若旧管线原先在运行则尝试重新拉起
                if old_cfg is not None:
                    self._configs[old_cfg.stream_id] = old_cfg
                    if old_cfg.enabled and was_running:
                        with contextlib.suppress(Exception):
                            self.add_and_start(old_cfg)
                else:
                    self._configs.pop(candidate.stream_id, None)
                raise

            # 5) 记录业务审计日志并返回最新摘要
            msg_key = "log.biz.stream_updated" if old_cfg is not None else "log.biz.stream_created"
            self._log.biz_info(
                message_key=msg_key,
                message_params={"name": candidate.name, "stream_id": candidate.stream_id},
                context={"stream_id": candidate.stream_id, "enabled": candidate.enabled, "rtsp_url": candidate.rtsp_url},
            )
            return self._serialize_summary(candidate.stream_id)

    def delete_stream(self, stream_id: str) -> bool:
        with self._lock:
            cfg = self._configs.pop(stream_id, None)
            pipeline = self._pipelines.pop(stream_id, None)
            if pipeline is not None:
                pipeline.stop()
            deleted_db = self._db.delete_stream(stream_id) if self._db is not None else False
            existed = cfg is not None or pipeline is not None or deleted_db
            if existed:
                name = cfg.name if cfg else stream_id
                self._log.biz_info(
                    message_key="log.biz.stream_deleted",
                    message_params={"name": name, "stream_id": stream_id},
                )
            return existed

    def stop_stream(self, stream_id: str) -> bool:
        with self._lock:
            pipeline = self._pipelines.get(stream_id)
            if pipeline is None:
                return False
            pipeline.stop()
            return True

    def restart_stream(self, stream_id: str) -> bool:
        with self._lock:
            cfg = self._configs.get(stream_id)
            if cfg is None:
                return False
            self.add_and_start(cfg)
            return True

    def stop_all(self) -> None:
        with self._lock:
            for stream_id in list(self._pipelines.keys()):
                self.stop_stream(stream_id)

    def get_pipeline(self, stream_id: str) -> StreamPipeline | None:
        return self._pipelines.get(stream_id)

    def get_stream_config(
        self,
        stream_id: str,
        *,
        sanitize_password: bool = True,
    ) -> StreamItemConfig | None:
        cfg = self._configs.get(stream_id)
        if cfg is None:
            return None
        if sanitize_password:
            return cfg.model_copy(update={"rtsp_url": sanitize_url(cfg.rtsp_url)})
        return cfg

    def export_streams(self, *, sanitize_password: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._configs[sid] for sid in sorted(self._configs.keys())]
        result: list[dict[str, Any]] = []
        for cfg in items:
            data = cfg.model_dump()
            if sanitize_password:
                data["rtsp_url"] = sanitize_url(data["rtsp_url"])
            result.append(data)
        return result

    def import_streams(
        self,
        items: list[StreamItemConfig],
        *,
        replace: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            # 1) 覆盖导入模式：先删除不在导入清单中的既有摄像头配置与管线
            if replace:
                incoming_ids = {item.stream_id for item in items}
                for existing_id in list(self._configs.keys()):
                    if existing_id not in incoming_ids:
                        self.delete_stream(existing_id)

            # 2) 逐路执行参数校验、热更新与持久化
            applied: list[str] = []
            for item in items:
                self.upsert_stream(item)
                applied.append(item.stream_id)
            return {"imported": len(applied), "stream_ids": applied}

    def probe_rtsp(
        self,
        rtsp_url: str,
        *,
        transport: str = "tcp",
        timeout_sec: float = 3.0,
        locale: str | None = None,
    ) -> dict[str, Any]:
        """探测 RTSP 地址连通性并尝试解 1 帧，返回分辨率、帧率与编码信息。"""
        # 1) 构造低延迟、带读超时的探测参数，防止坏地址阻塞接口线程
        timeout_us = str(int(max(0.5, timeout_sec) * 1_000_000))
        options: dict[str, str] = {
            "fflags": "nobuffer",
            "flags": "low_delay",
            "rw_timeout": timeout_us,
        }
        if rtsp_url.lower().startswith("rtsp://"):
            options["rtsp_transport"] = transport
            options["stimeout"] = timeout_us

        container = None
        try:
            # 2) 打开容器定位首个视频轨，并实测解码 1 帧以验证可读性（顺便兜底补全宽高）
            container = av.open(rtsp_url, options=options, timeout=(timeout_sec, timeout_sec))
            video_stream = next((s for s in container.streams if s.type == "video"), None)
            if video_stream is None:
                return {"ok": False, "error": t("api.stream.no_video_track", locale=locale)}

            width = int(video_stream.width or 0)
            height = int(video_stream.height or 0)
            fps = float(video_stream.average_rate) if video_stream.average_rate else 0.0
            codec = video_stream.codec_context.name if video_stream.codec_context else "unknown"

            for frame in container.decode(video_stream):
                width = width or frame.width
                height = height or frame.height
                break

            return {
                "ok": True,
                "width": width,
                "height": height,
                "fps": round(fps, 2),
                "codec": codec,
            }
        except Exception as exc:
            # 3) 将连接/解码异常转为前端可直接展示的结构化探测失败结果
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            if container is not None:
                with contextlib.suppress(Exception):
                    container.close()

    def get_meta(self, *, locale: str | None = None) -> dict[str, Any]:
        """返回前端动态配置表单所需的元信息（推理客户端 Schema、单流/跨流规则 Schema 与可用编码器）。"""
        inferences_meta: list[dict[str, Any]] = []
        for name in sorted(self._inference_factories.keys()):
            spec = self._inference_specs.get(name)
            if spec is not None:
                inferences_meta.append(spec.localize_meta(locale=locale))
            else:
                inferences_meta.append(
                    {
                        "name": name,
                        "label": name,
                        "description": t("api.inference.custom_desc", locale=locale),
                        "params_schema": {"type": "object", "properties": {}},
                    }
                )

        single_rules_meta = [
            self._single_rule_specs[name].localize_meta(locale=locale)
            for name in sorted(self._single_rule_specs.keys())
        ]
        multi_rules_meta = [
            self._multi_rule_specs[name].localize_meta(locale=locale)
            for name in sorted(self._multi_rule_specs.keys())
        ]

        best_enc = detect_best_h264_encoder(self._settings.ffmpeg_bin)
        return {
            "inferences": inferences_meta,
            "single_rules": single_rules_meta,
            "multi_rules": multi_rules_meta,
            "active_multi_rules": (
                self._rule_coordinator.list_rules() if self._rule_coordinator else []
            ),
            "recommended_encoder": best_enc,
            "encoders": ["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_videotoolbox"],
            "aspect_modes": [m.value for m in AspectMode],
            "transports": ["tcp", "udp"],
        }

    def _serialize_summary(self, stream_id: str) -> dict[str, Any]:
        cfg = self._configs[stream_id]
        pipeline = self._pipelines.get(stream_id)
        if pipeline is not None:
            metrics = pipeline.get_metrics()
            return {
                "stream_id": pipeline.stream_id,
                "name": pipeline.name,
                "rtsp_url": sanitize_url(cfg.rtsp_url),
                "enabled": cfg.enabled,
                "inference": cfg.inference,
                "rules_count": len([r for r in cfg.rules if r.enabled]),
                "state": metrics["ingest"]["state"],
                "running": pipeline.is_running(),
                "target_fps": cfg.target_fps,
                "src_fps": metrics["ingest"]["src_fps"],
                "out_fps": metrics["ingest"]["out_fps"],
                "avg_algo_ms": metrics["avg_algo_ms"],
                "processed_frames": metrics["processed_frames"],
                "play_urls": pipeline.get_play_urls(),
            }
        return {
            "stream_id": cfg.stream_id,
            "name": cfg.name,
            "rtsp_url": sanitize_url(cfg.rtsp_url),
            "enabled": cfg.enabled,
            "inference": cfg.inference,
            "rules_count": len([r for r in cfg.rules if r.enabled]),
            "state": StreamState.STOPPED.value,
            "running": False,
            "target_fps": cfg.target_fps,
            "src_fps": 0.0,
            "out_fps": 0.0,
            "avg_algo_ms": 0.0,
            "processed_frames": 0,
            "play_urls": {},
        }

    def list_streams(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._serialize_summary(sid) for sid in sorted(self._configs.keys())]
