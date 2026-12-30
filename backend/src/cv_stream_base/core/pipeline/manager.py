from __future__ import annotations

import contextlib
import math
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import av

from cv_stream_base.config import AppSettings, InferenceServiceConfig, StreamItemConfig, validate_rtsp_url
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import AspectMode, StreamState
from cv_stream_base.core.logging import ErrorCode, LogHub, sanitize_url
from cv_stream_base.core.pipeline.models import AlgorithmAdapter
from cv_stream_base.core.pipeline.renderer import OverlayLayer
from cv_stream_base.core.pipeline.runner import StreamPipeline
from cv_stream_base.core.publish import detect_best_h264_encoder

if TYPE_CHECKING:
    from cv_stream_base.core.storage import AppDatabase
    from cv_stream_base.inference import AsyncInferenceDispatcher, InferenceServiceRegistry, InferenceSpec
    from cv_stream_base.rules import RuleCoordinator, RuleSpec, RuleStateHub

InferenceFactory = Callable[[dict[str, Any]], AlgorithmAdapter]


def _preserve_masked_password(incoming_url: str, existing_url: str | None) -> str:
    """前端编辑流配置时若未修改脱敏密码（仍为 ***），自动保留原 RTSP 密码。"""
    if not existing_url:
        return incoming_url
    try:
        in_p, old_p = urlsplit(incoming_url), urlsplit(existing_url)
    except ValueError:
        return incoming_url
    in_host, old_host = in_p.hostname, old_p.hostname
    if (
        in_p.password == "***"  # noqa: S105 - 仅比对脱敏占位符而非硬编码真实密码
        and old_p.password is not None
        and in_p.scheme == old_p.scheme
        and in_p.username == old_p.username
        and in_host
        and old_host
        and in_host.lower() == old_host.lower()
        and "@" in in_p.netloc
    ):
        host_part = in_p.netloc.rsplit("@", 1)[1]
        netloc = f"{in_p.username or ''}:{old_p.password}@{host_part}"
        return urlunsplit((in_p.scheme, netloc, in_p.path, in_p.query, in_p.fragment))
    return incoming_url


class StreamAlreadyExistsError(ValueError):
    """新增摄像头时 stream_id 已存在。"""


class PipelineManager:
    """所有摄像头处理管线的统一注册表、持久化配置与生命周期管理器。"""

    def __init__(
        self,
        settings: AppSettings,
        log_hub: LogHub,
        service_registry: InferenceServiceRegistry,
        *,
        db: AppDatabase | None = None,
        inference_specs: dict[str, InferenceSpec] | None = None,
        single_rule_specs: dict[str, RuleSpec] | None = None,
        multi_rule_specs: dict[str, RuleSpec] | None = None,
        rule_coordinator: RuleCoordinator | None = None,
        rule_state_hub: RuleStateHub | None = None,
        inference_dispatcher: AsyncInferenceDispatcher | None = None,
        extra_overlay_layers: Sequence[OverlayLayer] | None = None,
    ) -> None:
        self._settings, self._log_hub, self._service_registry = settings, log_hub, service_registry
        self._log = log_hub.get_logger("pipeline_manager")
        self._inference_specs = dict(inference_specs or {})
        self._single_rule_specs = dict(single_rule_specs or {})
        self._multi_rule_specs = dict(multi_rule_specs or {})
        self._rule_coordinator, self._rule_state_hub, self._db = rule_coordinator, rule_state_hub, db
        self._inference_dispatcher = inference_dispatcher
        self._extra_overlay_layers = tuple(extra_overlay_layers or ())
        self._lock, self._op_lock = threading.RLock(), threading.RLock()
        self._stream_locks: dict[str, threading.RLock] = {}
        self._configs: dict[str, StreamItemConfig] = {}
        self._pipelines: dict[str, StreamPipeline] = {}

    def _get_stream_lock(self, stream_id: str) -> threading.RLock:
        """按 stream_id 懒创建细粒度锁，避免单路停流卡顿阻塞其他摄像头的生命周期操作。"""
        with self._lock:
            lock = self._stream_locks.get(stream_id)
            if lock is None:
                lock = threading.RLock()
                self._stream_locks[stream_id] = lock
            return lock

    def _pop_and_stop(self, stream_id: str, *, suppress: bool = False) -> bool:
        with self._lock:
            pipeline = self._pipelines.pop(stream_id, None)
        if pipeline is None:
            return False
        if suppress:
            with contextlib.suppress(Exception):
                pipeline.stop()
        else:
            pipeline.stop()
        return True

    def _find_incompatible_multi_rule(self, stream_id: str, mode: str) -> RuleSpec | None:
        if self._rule_coordinator is None:
            return None
        for mrule in self._rule_coordinator.list_rules():
            if not mrule.get("enabled", True) or stream_id not in mrule.get("stream_ids", []):
                continue
            m_spec = self._multi_rule_specs.get(str(mrule.get("rule", "")))
            if m_spec is not None and mode not in m_spec.supported_modes:
                return m_spec
        return None

    def _resolve_candidate(
        self,
        item: StreamItemConfig,
        old_url: str | None,
        *,
        locale: str | None = None,
    ) -> StreamItemConfig:
        resolved_url = _preserve_masked_password(item.rtsp_url, old_url)
        return self._validate_stream_processing(item.model_copy(update={"rtsp_url": resolved_url}), locale=locale)

    def start_all(self) -> None:
        with self._op_lock:
            if self._db is not None:
                if (seeded := self._db.seed_streams_if_empty(self._settings.streams)) > 0:
                    self._log.dev_info(t("log.dev.manager_seeded_streams"), count=seeded)
                items = self._db.list_streams()
            else:
                items = list(self._settings.streams)
            for item in items:
                with self._lock:
                    self._configs[item.stream_id] = item
                if not item.enabled:
                    self._log.dev_info(t("log.dev.manager_skip_disabled"), stream_id=item.stream_id)
                    continue
                try:
                    self.add_and_start(item)
                except Exception as exc:
                    self._log.biz_error(
                        message_key="log.biz.pipeline_algo_error",
                        message_params={"name": item.name},
                        code=ErrorCode.PIPE_INIT_ERROR,
                        dev_msg=f"Failed to start stream {item.stream_id} during start_all",
                        context={"stream_id": item.stream_id},
                        exc=exc,
                    )

    def _validate_services_update_unlocked(
        self, new_services: list[InferenceServiceConfig], *, locale: str | None = None
    ) -> list[InferenceServiceConfig]:
        """更新推理服务列表前的引用完整性与模式兼容性保护（调用方需已持有 self._op_lock）。"""
        normalized = self._service_registry.validate_configs(new_services, locale=locale)
        next_by_id = {s.service_id: s for s in normalized}
        with self._lock:
            all_streams = list(self._configs.values())
        for sid_key in {s.inference_service_id for s in all_streams}:
            referencing = [s for s in all_streams if s.inference_service_id == sid_key]
            target = next_by_id.get(sid_key)
            if target is None or (not target.enabled and any(s.enabled for s in referencing)):
                streams_str = ", ".join(s.stream_id for s in referencing)
                raise ValueError(t("api.service.in_use_delete", locale=locale, service_id=sid_key, streams=streams_str))
            spec = self._inference_specs.get(target.driver)
            new_mode = spec.output_mode if spec else "json"
            conflicts = [
                st.stream_id
                for st in referencing
                if any(
                    b.enabled
                    and (rs := self._single_rule_specs.get(b.rule)) is not None
                    and new_mode not in rs.supported_modes
                    for b in st.rules
                )
                or self._find_incompatible_multi_rule(st.stream_id, new_mode) is not None
            ]
            if conflicts:
                raise ValueError(
                    t(
                        "api.service.mode_conflict",
                        locale=locale,
                        service_id=sid_key,
                        mode=new_mode,
                        streams=", ".join(conflicts),
                    )
                )
        return normalized

    def validate_services_update(
        self, new_services: list[InferenceServiceConfig], *, locale: str | None = None
    ) -> list[InferenceServiceConfig]:
        """更新推理服务列表前的引用完整性与模式兼容性保护。"""
        with self._op_lock:
            return self._validate_services_update_unlocked(new_services, locale=locale)

    def apply_services_update(
        self,
        new_services: list[InferenceServiceConfig],
        *,
        db: AppDatabase | None = None,
        locale: str | None = None,
    ) -> list[InferenceServiceConfig]:
        """在同一 _op_lock 原子临界区内完成服务校验、热重载与持久化，消除与新建流的 TOCTOU 竞态。"""
        with self._op_lock:
            validated = self._validate_services_update_unlocked(new_services, locale=locale)
            target_db = db if db is not None else self._db
            previous_services = target_db.list_inference_services() if target_db is not None else []
            configured = self._service_registry.configure(validated, locale=locale)
            if target_db is not None:
                try:
                    target_db.replace_inference_services(configured)
                except Exception:
                    with contextlib.suppress(Exception):
                        self._service_registry.configure(previous_services, locale=locale)
                    raise
            return configured

    @staticmethod
    def _mode_error(spec: RuleSpec, mode: str, locale: str | None) -> ValueError:
        return ValueError(
            t(
                "api.rule.incompatible_mode",
                locale=locale,
                rule=t(spec.label_key, locale=locale),
                mode=mode,
                supported="/".join(spec.supported_modes),
            )
        )

    def _validate_stream_processing(self, item: StreamItemConfig, *, locale: str | None = None) -> StreamItemConfig:
        svc = self._service_registry.get_service(item.inference_service_id)
        if svc is None:
            raise ValueError(t("api.service.not_found", locale=locale, service_id=item.inference_service_id))
        if item.enabled and not svc.enabled:
            raise ValueError(t("api.service.disabled", locale=locale, service_id=item.inference_service_id))
        output_mode = self._service_registry.get_output_mode(item.inference_service_id)

        validated_rules, seen_rules = [], set()
        for binding in item.rules:
            if (rule_spec := self._single_rule_specs.get(binding.rule)) is None:
                raise ValueError(t("api.rule.not_found", locale=locale, rule=binding.rule))
            if binding.rule in seen_rules:
                raise ValueError(
                    t("api.rule.duplicate_binding", locale=locale, rule=t(rule_spec.label_key, locale=locale))
                )
            seen_rules.add(binding.rule)
            if binding.enabled and output_mode is not None and output_mode not in rule_spec.supported_modes:
                raise self._mode_error(rule_spec, output_mode, locale)
            validated_rules.append(
                binding.model_copy(
                    update={"params": rule_spec.params_model.model_validate(binding.params).model_dump()}
                )
            )
        if (
            output_mode is not None
            and (m_spec := self._find_incompatible_multi_rule(item.stream_id, output_mode)) is not None
        ):
            raise self._mode_error(m_spec, output_mode, locale)
        return item.model_copy(update={"rules": validated_rules})

    def _build_and_start_pipeline(self, item: StreamItemConfig) -> StreamPipeline:
        """构造并启动单路管线（调用方应已确保旧管线已停止，且不在 self._lock 内执行阻塞操作）。"""
        svc = self._service_registry.get_service(item.inference_service_id)
        if svc is None:
            msg = t("api.service.not_found", service_id=item.inference_service_id)
            self._log.biz_error(
                message_key="log.biz.pipeline_inference_missing",
                message_params={"name": item.name, "inference": item.inference_service_id},
                code=ErrorCode.PIPE_INIT_ERROR,
                dev_msg=t("log.dev.manager_inference_missing"),
                context={"stream_id": item.stream_id, "inference_service_id": item.inference_service_id},
            )
            raise KeyError(msg)
        if not svc.enabled:
            raise ValueError(t("api.service.disabled", service_id=item.inference_service_id))

        rules = []
        rule_names = []
        for b in item.rules:
            if not b.enabled:
                continue
            rule_spec = self._single_rule_specs.get(b.rule)
            if rule_spec is not None:
                rules.append(rule_spec.factory(b.params))
                rule_names.append(b.rule)
        pipeline = StreamPipeline(
            item,
            inference_client=self._service_registry.get_proxy(item.inference_service_id),
            mediamtx=self._settings.mediamtx,
            ffmpeg_bin=self._settings.ffmpeg_bin,
            log_hub=self._log_hub,
            rules=rules,
            rule_names=rule_names,
            rule_coordinator=self._rule_coordinator,
            rule_state_hub=self._rule_state_hub,
            inference_dispatcher=self._inference_dispatcher,
            db=self._db,
            heartbeat_interval_sec=self._settings.logging.biz.heartbeat_interval_sec,
            extra_overlay_layers=self._extra_overlay_layers,
            alert_snapshot_dir=(
                self._settings.storage.alert_snapshots_dir if self._settings.storage.alert_snapshots_enabled else None
            ),
            alert_snapshot_max_files=self._settings.storage.alert_snapshots_max_files,
        )
        try:
            pipeline.start()
        except Exception:
            with contextlib.suppress(Exception):
                pipeline.stop()
            raise
        with self._lock:
            self._configs[item.stream_id], self._pipelines[item.stream_id] = item, pipeline
        return pipeline

    def add_and_start(self, item: StreamItemConfig) -> StreamPipeline:
        with self._get_stream_lock(item.stream_id):
            self._pop_and_stop(item.stream_id)
            return self._build_and_start_pipeline(item)

    def create_stream(self, item: StreamItemConfig, *, locale: str | None = None) -> dict[str, Any]:
        """原子校验 stream_id 唯一性并创建热启动单路摄像头，消除并发 TOCTOU 竞态。"""
        with self._get_stream_lock(item.stream_id):
            with self._lock:
                if item.stream_id in self._configs:
                    raise StreamAlreadyExistsError(
                        t("api.stream.already_exists", locale=locale, stream_id=item.stream_id)
                    )
            return self.upsert_stream(item, locale=locale)

    def upsert_stream(self, item: StreamItemConfig, *, locale: str | None = None) -> dict[str, Any]:
        """新增或热更新单路摄像头全量配置（支持失败自动回滚与密码保留）。"""
        with self._get_stream_lock(item.stream_id):
            with self._lock:
                old_cfg = self._configs.get(item.stream_id)
                old_pipeline = self._pipelines.get(item.stream_id)
                was_running = old_pipeline is not None and old_pipeline.is_running()
            candidate = self._resolve_candidate(item, old_cfg.rtsp_url if old_cfg else None, locale=locale)
            self._pop_and_stop(item.stream_id)
            try:
                if candidate.enabled:
                    self._build_and_start_pipeline(candidate)
                else:
                    with self._lock:
                        self._configs[candidate.stream_id] = candidate
                if self._db is not None:
                    self._db.upsert_stream(candidate)
            except Exception:
                self._pop_and_stop(candidate.stream_id, suppress=True)
                if old_cfg is not None:
                    with self._lock:
                        self._configs[old_cfg.stream_id] = old_cfg
                    if old_cfg.enabled and was_running:
                        with contextlib.suppress(Exception):
                            self._build_and_start_pipeline(old_cfg)
                else:
                    with self._lock:
                        self._configs.pop(candidate.stream_id, None)
                raise
            msg_key = "log.biz.stream_updated" if old_cfg is not None else "log.biz.stream_created"
            self._log.biz_info(
                message_key=msg_key,
                message_params={"name": candidate.name, "stream_id": candidate.stream_id},
                context={
                    "stream_id": candidate.stream_id,
                    "enabled": candidate.enabled,
                    "rtsp_url": candidate.rtsp_url,
                },
            )
            return self._serialize_summary(candidate.stream_id)

    def delete_stream(self, stream_id: str) -> bool:
        with self._get_stream_lock(stream_id):
            deleted_db = self._db.delete_stream(stream_id) if self._db is not None else False
            with self._lock:
                cfg, pipeline = self._configs.pop(stream_id, None), self._pipelines.pop(stream_id, None)
            if pipeline is not None:
                pipeline.stop()
            if self._rule_coordinator is not None:
                self._rule_coordinator.remove_stream(stream_id)
            if self._rule_state_hub is not None:
                self._rule_state_hub.clear_owner("single", stream_id)
            if cfg is not None or pipeline is not None or deleted_db:
                self._log.biz_info(
                    message_key="log.biz.stream_deleted",
                    message_params={"name": cfg.name if cfg else stream_id, "stream_id": stream_id},
                )
                return True
            return False

    def stop_stream(self, stream_id: str) -> bool:
        with self._get_stream_lock(stream_id):
            return self._pop_and_stop(stream_id)

    def restart_stream(self, stream_id: str) -> bool:
        with self._get_stream_lock(stream_id):
            with self._lock:
                cfg = self._configs.get(stream_id)
            if cfg is None:
                return False
            if not cfg.enabled:
                raise ValueError(f"Stream {stream_id!r} is disabled")
            self.add_and_start(cfg)
            return True

    def stop_all(self) -> None:
        with self._op_lock:
            with self._lock:
                pipelines = list(self._pipelines.values())
                self._pipelines.clear()
            if not pipelines:
                return

            def _safe_stop(p: StreamPipeline) -> None:
                with contextlib.suppress(Exception):
                    p.stop()

            with ThreadPoolExecutor(max_workers=min(16, len(pipelines)), thread_name_prefix="cv-stop") as pool:
                list(pool.map(_safe_stop, pipelines))

    def get_pipeline(self, stream_id: str) -> StreamPipeline | None:
        with self._lock:
            return self._pipelines.get(stream_id)

    def get_stream_config(self, stream_id: str, *, sanitize_password: bool = True) -> StreamItemConfig | None:
        with self._lock:
            cfg = self._configs.get(stream_id)
        return cfg.model_copy(update={"rtsp_url": sanitize_url(cfg.rtsp_url)}) if cfg and sanitize_password else cfg

    def export_streams(self, *, sanitize_password: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._configs[sid] for sid in sorted(self._configs)]
        return [
            {**d, "rtsp_url": sanitize_url(d["rtsp_url"])} if sanitize_password else d
            for d in (cfg.model_dump() for cfg in items)
        ]

    def import_streams(self, items: list[StreamItemConfig], *, replace: bool = False) -> dict[str, Any]:
        with self._op_lock:
            seen_ids: set[str] = set()
            for item in items:
                if item.stream_id in seen_ids:
                    raise ValueError(f"Duplicate stream_id in import: {item.stream_id!r}")
                seen_ids.add(item.stream_id)
            with self._lock:
                existing_by_id = dict(self._configs)
            validated = [
                self._resolve_candidate(
                    i, existing_by_id[i.stream_id].rtsp_url if i.stream_id in existing_by_id else None
                )
                for i in items
            ]
            applied = [self.upsert_stream(item) and item.stream_id for item in validated]
            if replace:
                incoming = {item.stream_id for item in validated}
                for sid in [k for k in existing_by_id if k not in incoming]:
                    self.delete_stream(sid)
            return {"imported": len(applied), "stream_ids": applied}

    def probe_rtsp(
        self,
        rtsp_url: str,
        *,
        transport: str = "tcp",
        timeout_sec: float = 3.0,
        stream_id: str | None = None,
        locale: str | None = None,
    ) -> dict[str, Any]:
        """探测 RTSP 地址连通性并尝试解 1 帧，返回分辨率、帧率与编码信息。"""
        resolved_url = rtsp_url
        if stream_id is not None and "***" in rtsp_url:
            with self._lock:
                existing_cfg = self._configs.get(stream_id)
            if existing_cfg is not None:
                resolved_url = _preserve_masked_password(rtsp_url, existing_cfg.rtsp_url)
        try:
            resolved_url = validate_rtsp_url(resolved_url)
        except ValueError as exc:
            return {"ok": False, "error": sanitize_url(str(exc))}

        clamped_timeout = max(0.5, min(float(timeout_sec), 30.0)) if math.isfinite(timeout_sec) else 3.0
        timeout_us = str(int(clamped_timeout * 1_000_000))
        options: dict[str, str] = {"fflags": "nobuffer", "flags": "low_delay", "rw_timeout": timeout_us}
        if resolved_url.lower().startswith(("rtsp://", "rtsps://")):
            options.update({"rtsp_transport": transport, "timeout": timeout_us})

        container = None
        try:
            container = av.open(resolved_url, options=options, timeout=(clamped_timeout, clamped_timeout))
            if not container.streams.video:
                return {"ok": False, "error": t("api.stream.no_video_track", locale=locale)}
            vs = container.streams.video[0]
            w, h = int(vs.width or 0), int(vs.height or 0)
            fps = float(vs.average_rate) if vs.average_rate else 0.0
            codec = vs.codec_context.name if vs.codec_context else "unknown"
            for frame in container.decode(vs):
                if isinstance(frame, av.VideoFrame):
                    return {
                        "ok": True,
                        "width": w or frame.width,
                        "height": h or frame.height,
                        "fps": round(fps, 2),
                        "codec": codec,
                    }
            return {"ok": False, "error": "No video frames decoded from stream"}
        except Exception as exc:
            return {"ok": False, "error": sanitize_url(f"{type(exc).__name__}: {exc}")}
        finally:
            with contextlib.suppress(Exception):
                if container is not None:
                    container.close()

    def get_meta(self, *, locale: str | None = None) -> dict[str, Any]:
        """返回前端动态配置表单所需的元信息。"""
        loc = lambda d: [d[k].localize_meta(locale=locale) for k in sorted(d)]  # noqa: E731
        return {
            "inference_drivers": loc(self._inference_specs),
            "inference_services": self._service_registry.list_services(),
            "single_rules": loc(self._single_rule_specs),
            "multi_rules": loc(self._multi_rule_specs),
            "active_multi_rules": self._rule_coordinator.list_rules() if self._rule_coordinator else [],
            "recommended_encoder": detect_best_h264_encoder(self._settings.ffmpeg_bin),
            "encoders": ["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_videotoolbox"],
            "aspect_modes": [m.value for m in AspectMode],
            "transports": ["tcp", "udp"],
        }

    def _serialize_summary(self, stream_id: str) -> dict[str, Any]:
        with self._lock:
            cfg, pipeline = self._configs[stream_id], self._pipelines.get(stream_id)
        return self._serialize_summary_from_snapshot(cfg, pipeline)

    def _serialize_summary_from_snapshot(
        self, cfg: StreamItemConfig, pipeline: StreamPipeline | None
    ) -> dict[str, Any]:
        svc = self._service_registry.get_service(cfg.inference_service_id)
        m = pipeline.get_metrics() if pipeline is not None else None
        ing = m["ingest"] if m else {}
        active_rules_map: dict[str, bool] = {}
        for r in cfg.rules:
            if r.enabled:
                # 同名规则重复挂载时，只要任一实例开启语音即视为该规则具备语音输出能力
                active_rules_map[r.rule] = active_rules_map.get(r.rule, False) or bool(
                    r.params.get("voice_enabled", True)
                )
        return {
            "stream_id": pipeline.stream_id if pipeline else cfg.stream_id,
            "station_id": cfg.station_id,
            "name": pipeline.name if pipeline else cfg.name,
            "rtsp_url": sanitize_url(cfg.rtsp_url),
            "enabled": cfg.enabled,
            "inference_service_id": cfg.inference_service_id,
            "inference_service_name": svc.name if svc else cfg.inference_service_id,
            "rules_count": sum(1 for r in cfg.rules if r.enabled),
            "active_rules": [{"rule": k, "voice_enabled": v} for k, v in active_rules_map.items()],
            "state": ing.get("state", StreamState.STOPPED.value),
            "running": pipeline.is_running() if pipeline else False,
            "target_fps": cfg.target_fps,
            "src_fps": ing.get("src_fps", 0.0),
            "out_fps": ing.get("out_fps", 0.0),
            "avg_algo_ms": m["avg_algo_ms"] if m else 0.0,
            "processed_frames": m["processed_frames"] if m else 0,
            "play_urls": pipeline.get_play_urls() if pipeline else {},
        }

    def list_streams(self) -> list[dict[str, Any]]:
        with self._lock:
            snapshots = [(self._configs[sid], self._pipelines.get(sid)) for sid in sorted(self._configs.keys())]
        return [self._serialize_summary_from_snapshot(cfg, pipeline) for cfg, pipeline in snapshots]
