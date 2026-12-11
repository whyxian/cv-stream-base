from __future__ import annotations

import contextlib
import math
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import av

from cv_stream_base.config import AppSettings, InferenceServiceConfig, StreamItemConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import AspectMode, StreamState
from cv_stream_base.core.logging import ErrorCode, LogHub, sanitize_url
from cv_stream_base.core.pipeline.models import AlgorithmAdapter
from cv_stream_base.core.pipeline.runner import StreamPipeline
from cv_stream_base.core.publish import detect_best_h264_encoder

if TYPE_CHECKING:
    from cv_stream_base.core.storage import AppDatabase
    from cv_stream_base.inference import InferenceServiceRegistry, InferenceSpec
    from cv_stream_base.rules import RuleCoordinator, RuleSpec, RuleStateHub

InferenceFactory = Callable[[dict[str, Any]], AlgorithmAdapter]


def _preserve_masked_password(incoming_url: str, existing_url: str | None) -> str:
    """前端编辑流配置时若未修改脱敏密码（仍为 ***），自动保留原 RTSP 密码（支持 IPv6、空用户名及路径/密码含 @）。"""
    if not existing_url:
        return incoming_url
    try:
        in_parts = urlsplit(incoming_url)
        old_parts = urlsplit(existing_url)
    except ValueError:
        return incoming_url
    if (
        in_parts.password == "***"
        and old_parts.password is not None
        and in_parts.scheme == old_parts.scheme
        and in_parts.username == old_parts.username
        and in_parts.hostname is not None
        and old_parts.hostname is not None
        and in_parts.hostname.lower() == old_parts.hostname.lower()
        and "@" in in_parts.netloc
    ):
        host_part = in_parts.netloc.rsplit("@", 1)[1]
        userinfo = f"{in_parts.username or ''}:{old_parts.password}"
        return urlunsplit(
            (in_parts.scheme, f"{userinfo}@{host_part}", in_parts.path, in_parts.query, in_parts.fragment)
        )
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
    ) -> None:
        self._settings = settings
        self._log_hub = log_hub
        self._log = log_hub.get_logger("pipeline_manager")
        self._service_registry = service_registry
        self._inference_specs = dict(inference_specs or {})
        self._single_rule_specs = dict(single_rule_specs or {})
        self._multi_rule_specs = dict(multi_rule_specs or {})
        self._rule_coordinator = rule_coordinator
        self._rule_state_hub = rule_state_hub
        self._db = db
        self._lock = threading.RLock()
        self._op_lock = threading.RLock()
        self._configs: dict[str, StreamItemConfig] = {}
        self._pipelines: dict[str, StreamPipeline] = {}

    def start_all(self) -> None:
        with self._op_lock:
            # 1) 启用 SQLite 时：空库先用 settings.yaml 播种，再以持久化数据库为准加载全量流列表
            if self._db is not None:
                seeded = self._db.seed_streams_if_empty(self._settings.streams)
                if seeded > 0:
                    self._log.dev_info(t("log.dev.manager_seeded_streams"), count=seeded)
                items = self._db.list_streams()
            else:
                items = list(self._settings.streams)

            # 2) 登记全部流配置并仅拉起 enabled=True 的管线（单路启动失败不影响其余摄像头）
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

    def validate_services_update(
        self,
        new_services: list[InferenceServiceConfig],
        *,
        locale: str | None = None,
    ) -> list[InferenceServiceConfig]:
        """
        更新推理服务列表前的引用完整性与模式兼容性保护：
        1) 禁止删除或禁用仍被摄像头引用的推理服务；
        2) 若修改服务协议导致 output_mode 变化，检查是否与已绑定摄像头的单流/跨流启用规则冲突。
        """
        with self._op_lock:
            normalized = self._service_registry.validate_configs(new_services, locale=locale)
            next_by_id = {s.service_id: s for s in normalized}

            with self._lock:
                all_streams = list(self._configs.values())
            active_multi_rules = self._rule_coordinator.list_rules() if self._rule_coordinator is not None else []

            # 1) 检查是否有被摄像头引用的服务被删除或禁用
            for sid_key in {s.inference_service_id for s in all_streams}:
                referencing = [s for s in all_streams if s.inference_service_id == sid_key]
                target = next_by_id.get(sid_key)
                if target is None or (not target.enabled and any(s.enabled for s in referencing)):
                    names = ", ".join(s.stream_id for s in referencing)
                    raise ValueError(
                        t(
                            "api.service.in_use_delete",
                            locale=locale,
                            service_id=sid_key,
                            streams=names,
                        )
                    )

                # 2) 检查协议变更后的 output_mode 是否与已绑定摄像头的单流/跨流启用规则兼容
                spec = self._inference_specs.get(target.driver)
                new_mode = spec.output_mode if spec else "json"
                conflict_streams: list[str] = []
                for st in referencing:
                    has_conflict = False
                    for binding in st.rules:
                        if not binding.enabled:
                            continue
                        rule_spec = self._single_rule_specs.get(binding.rule)
                        if rule_spec is not None and new_mode not in rule_spec.supported_modes:
                            has_conflict = True
                            break
                    if not has_conflict:
                        for mrule in active_multi_rules:
                            if not mrule.get("enabled", True):
                                continue
                            if st.stream_id not in mrule.get("stream_ids", []):
                                continue
                            m_spec = self._multi_rule_specs.get(str(mrule.get("rule", "")))
                            if m_spec is not None and new_mode not in m_spec.supported_modes:
                                has_conflict = True
                                break
                    if has_conflict:
                        conflict_streams.append(st.stream_id)
                if conflict_streams:
                    raise ValueError(
                        t(
                            "api.service.mode_conflict",
                            locale=locale,
                            service_id=sid_key,
                            mode=new_mode,
                            streams=", ".join(conflict_streams),
                        )
                    )

            return normalized

    def _validate_stream_processing(
        self,
        item: StreamItemConfig,
        *,
        locale: str | None = None,
    ) -> StreamItemConfig:
        # 1) 校验绑定的推理服务是否存在且处于可用态
        svc = self._service_registry.get_service(item.inference_service_id)
        if svc is None:
            raise ValueError(t("api.service.not_found", locale=locale, service_id=item.inference_service_id))
        if item.enabled and not svc.enabled:
            raise ValueError(t("api.service.disabled", locale=locale, service_id=item.inference_service_id))
        output_mode = self._service_registry.get_output_mode(item.inference_service_id)

        # 2) 校验单流后处理规则链中的每条规则、唯一性、输出模式兼容性及其参数
        validated_rules = []
        seen_rules: set[str] = set()
        for binding in item.rules:
            rule_spec = self._single_rule_specs.get(binding.rule)
            if rule_spec is None:
                raise ValueError(t("api.rule.not_found", locale=locale, rule=binding.rule))
            if binding.rule in seen_rules:
                raise ValueError(
                    t("api.rule.duplicate_binding", locale=locale, rule=t(rule_spec.label_key, locale=locale))
                )
            seen_rules.add(binding.rule)
            if binding.enabled and output_mode is not None and output_mode not in rule_spec.supported_modes:
                raise ValueError(
                    t(
                        "api.rule.incompatible_mode",
                        locale=locale,
                        rule=t(rule_spec.label_key, locale=locale),
                        mode=output_mode,
                        supported="/".join(rule_spec.supported_modes),
                    )
                )
            validated_rule_params = rule_spec.params_model.model_validate(binding.params).model_dump()
            validated_rules.append(binding.model_copy(update={"params": validated_rule_params}))

        # 3) 校验跨摄像头联动规则的 output_mode 兼容性（核心不变量 #3）
        if output_mode is not None and self._rule_coordinator is not None:
            for mrule in self._rule_coordinator.list_rules():
                if not mrule.get("enabled", True):
                    continue
                if item.stream_id not in mrule.get("stream_ids", []):
                    continue
                m_spec = self._multi_rule_specs.get(str(mrule.get("rule", "")))
                if m_spec is not None and output_mode not in m_spec.supported_modes:
                    raise ValueError(
                        t(
                            "api.rule.incompatible_mode",
                            locale=locale,
                            rule=t(m_spec.label_key, locale=locale),
                            mode=output_mode,
                            supported="/".join(m_spec.supported_modes),
                        )
                    )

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
                context={
                    "stream_id": item.stream_id,
                    "inference_service_id": item.inference_service_id,
                },
            )
            raise KeyError(msg)
        if not svc.enabled:
            raise ValueError(t("api.service.disabled", service_id=item.inference_service_id))

        inference_proxy = self._service_registry.get_proxy(item.inference_service_id)
        rule_instances = []
        for binding in item.rules:
            if not binding.enabled:
                continue
            rule_spec = self._single_rule_specs.get(binding.rule)
            if rule_spec is not None:
                rule_instances.append(rule_spec.factory(binding.params))

        pipeline = StreamPipeline(
            item,
            inference_client=inference_proxy,
            mediamtx=self._settings.mediamtx,
            ffmpeg_bin=self._settings.ffmpeg_bin,
            log_hub=self._log_hub,
            rules=rule_instances,
            rule_coordinator=self._rule_coordinator,
            rule_state_hub=self._rule_state_hub,
            db=self._db,
            heartbeat_interval_sec=self._settings.logging.biz.heartbeat_interval_sec,
        )
        try:
            pipeline.start()
        except Exception:
            with contextlib.suppress(Exception):
                pipeline.stop()
            raise
        with self._lock:
            self._configs[item.stream_id] = item
            self._pipelines[item.stream_id] = pipeline
        return pipeline

    def add_and_start(self, item: StreamItemConfig) -> StreamPipeline:
        with self._op_lock:
            # 1) 若同名管线已在运行，先在锁外彻底停止以避免重复拉流与死锁
            with self._lock:
                old_pipeline = self._pipelines.pop(item.stream_id, None)
            if old_pipeline is not None:
                old_pipeline.stop()

            # 2) 通过 InferenceServiceRegistry 获取轻量热切代理，并实例化单流后处理规则链
            return self._build_and_start_pipeline(item)

    def create_stream(self, item: StreamItemConfig, *, locale: str | None = None) -> dict[str, Any]:
        """原子校验 stream_id 唯一性并创建热启动单路摄像头，消除并发 TOCTOU 竞态。"""
        with self._op_lock:
            with self._lock:
                if item.stream_id in self._configs:
                    raise StreamAlreadyExistsError(
                        t("api.stream.already_exists", locale=locale, stream_id=item.stream_id)
                    )
            return self.upsert_stream(item, locale=locale)

    def upsert_stream(self, item: StreamItemConfig, *, locale: str | None = None) -> dict[str, Any]:
        """
        新增或热更新单路摄像头全量配置（支持失败自动回滚与密码保留）。
        """
        with self._op_lock:
            # 1) 快照旧配置与运行态，供后续热启动或写库失败时回滚
            with self._lock:
                old_cfg = self._configs.get(item.stream_id)
                old_pipeline = self._pipelines.get(item.stream_id)
                was_running = old_pipeline is not None and old_pipeline.is_running()

            # 2) 还原未改动的脱敏密码（***），并对推理参数与规则链执行 Pydantic 强校验
            resolved_url = _preserve_masked_password(item.rtsp_url, old_cfg.rtsp_url if old_cfg else None)
            candidate = self._validate_stream_processing(
                item.model_copy(update={"rtsp_url": resolved_url}),
                locale=locale,
            )

            # 3) 在 self._lock 外停止并移除旧管线，避免持锁 join 阻塞读接口
            with self._lock:
                popped_old = self._pipelines.pop(item.stream_id, None)
            if popped_old is not None:
                popped_old.stop()

            try:
                if candidate.enabled:
                    self._build_and_start_pipeline(candidate)
                else:
                    with self._lock:
                        self._configs[candidate.stream_id] = candidate
                if self._db is not None:
                    self._db.upsert_stream(candidate)
            except Exception:
                # 4) 热更新失败自动回滚：先停掉并清理本次新建的僵尸管线，再按旧状态恢复
                with self._lock:
                    zombie = self._pipelines.pop(candidate.stream_id, None)
                if zombie is not None:
                    with contextlib.suppress(Exception):
                        zombie.stop()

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

            # 5) 记录业务审计日志并返回最新摘要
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
            with self._lock:
                return self._serialize_summary(candidate.stream_id)

    def delete_stream(self, stream_id: str) -> bool:
        with self._op_lock:
            deleted_db = self._db.delete_stream(stream_id) if self._db is not None else False
            with self._lock:
                cfg = self._configs.pop(stream_id, None)
                pipeline = self._pipelines.pop(stream_id, None)
            if pipeline is not None:
                pipeline.stop()
            existed = cfg is not None or pipeline is not None or deleted_db
            if existed:
                name = cfg.name if cfg else stream_id
                self._log.biz_info(
                    message_key="log.biz.stream_deleted",
                    message_params={"name": name, "stream_id": stream_id},
                )
            return existed

    def stop_stream(self, stream_id: str) -> bool:
        with self._op_lock:
            with self._lock:
                pipeline = self._pipelines.pop(stream_id, None)
            if pipeline is None:
                return False
            pipeline.stop()
            return True

    def restart_stream(self, stream_id: str) -> bool:
        with self._op_lock:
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
            for pipeline in pipelines:
                with contextlib.suppress(Exception):
                    pipeline.stop()

    def get_pipeline(self, stream_id: str) -> StreamPipeline | None:
        with self._lock:
            return self._pipelines.get(stream_id)

    def get_stream_config(
        self,
        stream_id: str,
        *,
        sanitize_password: bool = True,
    ) -> StreamItemConfig | None:
        with self._lock:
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
        with self._op_lock:
            # 1) 拒绝重复 stream_id 并先校验全部导入项（含密码还原与规则兼容），确保校验失败不破坏既有数据
            seen_ids: set[str] = set()
            for item in items:
                if item.stream_id in seen_ids:
                    raise ValueError(f"Duplicate stream_id in import: {item.stream_id!r}")
                seen_ids.add(item.stream_id)

            with self._lock:
                existing_by_id = dict(self._configs)
            validated_items: list[StreamItemConfig] = []
            for item in items:
                old_cfg = existing_by_id.get(item.stream_id)
                resolved_url = _preserve_masked_password(item.rtsp_url, old_cfg.rtsp_url if old_cfg else None)
                validated_items.append(
                    self._validate_stream_processing(item.model_copy(update={"rtsp_url": resolved_url}))
                )

            # 2) 先逐路执行热更新与持久化，再在覆盖导入模式下清理未包含的旧流（避免中途失败丢失旧数据）
            applied: list[str] = []
            for item in validated_items:
                self.upsert_stream(item)
                applied.append(item.stream_id)

            if replace:
                incoming_ids = {item.stream_id for item in validated_items}
                for existing_id in list(existing_by_id.keys()):
                    if existing_id not in incoming_ids:
                        self.delete_stream(existing_id)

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
        # 1) 若传入 stream_id 且 URL 密码为脱敏 ***，从已保存配置还原真实密码
        resolved_url = rtsp_url
        if stream_id is not None and "***" in rtsp_url:
            with self._lock:
                existing_cfg = self._configs.get(stream_id)
            if existing_cfg is not None:
                resolved_url = _preserve_masked_password(rtsp_url, existing_cfg.rtsp_url)

        # 2) 构造低延迟、带读超时的探测参数，防止坏地址或极端超时阻塞接口线程
        clamped_timeout = max(0.5, min(float(timeout_sec), 30.0)) if math.isfinite(timeout_sec) else 3.0
        timeout_us = str(int(clamped_timeout * 1_000_000))
        options: dict[str, str] = {
            "fflags": "nobuffer",
            "flags": "low_delay",
            "rw_timeout": timeout_us,
        }
        if resolved_url.lower().startswith(("rtsp://", "rtsps://")):
            options["rtsp_transport"] = transport
            options["timeout"] = timeout_us

        container = None
        try:
            # 3) 打开容器定位首个视频轨，并实测解码至少 1 帧以验证可读性（顺便兜底补全宽高）
            container = av.open(resolved_url, options=options, timeout=(clamped_timeout, clamped_timeout))
            video_stream = container.streams.video[0] if container.streams.video else None
            if video_stream is None:
                return {"ok": False, "error": t("api.stream.no_video_track", locale=locale)}

            width = int(video_stream.width or 0)
            height = int(video_stream.height or 0)
            fps = float(video_stream.average_rate) if video_stream.average_rate else 0.0
            codec = video_stream.codec_context.name if video_stream.codec_context else "unknown"

            decoded_frame = False
            for frame in container.decode(video_stream):
                if isinstance(frame, av.VideoFrame):
                    width = width or frame.width
                    height = height or frame.height
                    decoded_frame = True
                    break

            if not decoded_frame:
                return {"ok": False, "error": "No video frames decoded from stream"}

            return {
                "ok": True,
                "width": width,
                "height": height,
                "fps": round(fps, 2),
                "codec": codec,
            }
        except Exception as exc:
            # 3) 将连接/解码异常转为前端可直接展示的结构化探测失败结果（脱敏 URL 凭证）
            return {"ok": False, "error": sanitize_url(f"{type(exc).__name__}: {exc}")}
        finally:
            if container is not None:
                with contextlib.suppress(Exception):
                    container.close()

    def get_meta(self, *, locale: str | None = None) -> dict[str, Any]:
        """返回前端动态配置表单所需的元信息（协议驱动 Schema、已登记推理服务、单流/跨流规则 Schema）。"""
        drivers_meta = [
            self._inference_specs[name].localize_meta(locale=locale) for name in sorted(self._inference_specs.keys())
        ]
        single_rules_meta = [
            self._single_rule_specs[name].localize_meta(locale=locale)
            for name in sorted(self._single_rule_specs.keys())
        ]
        multi_rules_meta = [
            self._multi_rule_specs[name].localize_meta(locale=locale) for name in sorted(self._multi_rule_specs.keys())
        ]

        best_enc = detect_best_h264_encoder(self._settings.ffmpeg_bin)
        return {
            "inference_drivers": drivers_meta,
            "inference_services": self._service_registry.list_services(),
            "single_rules": single_rules_meta,
            "multi_rules": multi_rules_meta,
            "active_multi_rules": (self._rule_coordinator.list_rules() if self._rule_coordinator else []),
            "recommended_encoder": best_enc,
            "encoders": ["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_videotoolbox"],
            "aspect_modes": [m.value for m in AspectMode],
            "transports": ["tcp", "udp"],
        }

    def _serialize_summary(self, stream_id: str) -> dict[str, Any]:
        with self._lock:
            cfg = self._configs[stream_id]
            pipeline = self._pipelines.get(stream_id)
        return self._serialize_summary_from_snapshot(cfg, pipeline)

    def _serialize_summary_from_snapshot(
        self,
        cfg: StreamItemConfig,
        pipeline: StreamPipeline | None,
    ) -> dict[str, Any]:
        svc = self._service_registry.get_service(cfg.inference_service_id)
        svc_name = svc.name if svc else cfg.inference_service_id
        if pipeline is not None:
            metrics = pipeline.get_metrics()
            return {
                "stream_id": pipeline.stream_id,
                "name": pipeline.name,
                "rtsp_url": sanitize_url(cfg.rtsp_url),
                "enabled": cfg.enabled,
                "inference_service_id": cfg.inference_service_id,
                "inference_service_name": svc_name,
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
            "inference_service_id": cfg.inference_service_id,
            "inference_service_name": svc_name,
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
            snapshots = [(self._configs[sid], self._pipelines.get(sid)) for sid in sorted(self._configs.keys())]
        return [self._serialize_summary_from_snapshot(cfg, pipeline) for cfg, pipeline in snapshots]
