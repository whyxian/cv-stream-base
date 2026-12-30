from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from cv_stream_base.core.i18n import t
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.models import AlgoAlert
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.inference.dispatcher import AsyncInferenceDispatcher, SecondaryInferenceRequest
from cv_stream_base.rules.base import MultiStreamRule
from cv_stream_base.rules.models import (
    FrameInferenceSnapshot,
    MultiStreamRuleConfig,
    RuleContext,
    RuleSpec,
)
from cv_stream_base.rules.state_machine import RuleStateHub, RuleStateSnapshot


@dataclass
class _RegisteredMultiRule:
    config: MultiStreamRuleConfig
    instance: MultiStreamRule | None
    lock: threading.Lock = field(default_factory=threading.Lock)


class RuleCoordinator:
    """
    跨摄像头规则协调器（位于 PipelineManager 同级）：
    1) 线程安全地缓存每路视频流的最新 FrameInferenceSnapshot；
    2) 每当任一摄像头产出新推理帧，立即触发订阅了该 stream_id 的跨流联合规则；
    3) 将触发的联合告警统一推送到 LogHub（L1 SSE）并双写至 SQLite events 表。
    """

    def __init__(
        self,
        *,
        multi_rule_specs: dict[str, RuleSpec],
        log_hub: LogHub | None = None,
        db: AppDatabase | None = None,
        rule_state_hub: RuleStateHub | None = None,
        inference_dispatcher: AsyncInferenceDispatcher | None = None,
        station_resolver: Callable[[str], str] | None = None,
    ) -> None:
        self._specs = dict(multi_rule_specs)
        self._log_hub = log_hub
        self._log = log_hub.get_logger("rule_coordinator") if log_hub else None
        self._db = db
        self._rule_state_hub = rule_state_hub
        self._inference_dispatcher = inference_dispatcher
        self._station_resolver = station_resolver
        self._lock = threading.RLock()
        self._latest: dict[str, FrameInferenceSnapshot] = {}
        self._rules: dict[str, _RegisteredMultiRule] = {}

    def _build_validated(
        self,
        configs: list[MultiStreamRuleConfig],
        *,
        locale: str | None = None,
    ) -> tuple[dict[str, _RegisteredMultiRule], list[MultiStreamRuleConfig]]:
        validated_entries: dict[str, _RegisteredMultiRule] = {}
        validated_configs: list[MultiStreamRuleConfig] = []

        # 1) 先在锁外/临时字典完成全量校验与实例化，确保任一条规则参数非法或组合重复时不会破坏旧状态
        seen_combos: dict[tuple[str, tuple[str, ...]], str] = {}
        for cfg in configs:
            spec = self._specs.get(cfg.rule)
            if spec is None:
                raise ValueError(t("api.rule.not_found", locale=locale, rule=cfg.rule))
            if cfg.rule_id in validated_entries:
                raise ValueError(t("api.rule.duplicate_multi_id", locale=locale, rule_id=cfg.rule_id))
            deduped_streams = [sid.strip() for sid in dict.fromkeys(cfg.stream_ids) if sid.strip()]
            unique_streams = tuple(sorted(set(deduped_streams)))
            if len(unique_streams) < 2:
                raise ValueError(f"Multi-stream rule '{cfg.rule_id}' requires at least 2 distinct non-empty stream_ids")
            combo_key = (cfg.rule, unique_streams)
            if combo_key in seen_combos:
                raise ValueError(
                    t(
                        "api.rule.duplicate_multi_binding",
                        locale=locale,
                        rule=t(spec.label_key, locale=locale),
                        streams=", ".join(unique_streams),
                    )
                )
            seen_combos[combo_key] = cfg.rule_id
            validated_params = spec.params_model.model_validate(cfg.params).model_dump()
            normalized_cfg = cfg.model_copy(update={"params": validated_params, "stream_ids": deduped_streams})
            instance = spec.factory(validated_params) if normalized_cfg.enabled else None
            validated_entries[normalized_cfg.rule_id] = _RegisteredMultiRule(
                config=normalized_cfg,
                instance=instance,
            )
            validated_configs.append(normalized_cfg)
        return validated_entries, validated_configs

    def validate_configs(
        self,
        configs: list[MultiStreamRuleConfig],
        *,
        locale: str | None = None,
    ) -> list[MultiStreamRuleConfig]:
        """校验全量跨摄像头联合规则配置（不修改当前运行态，供持久化前预校验）。"""
        _, validated_configs = self._build_validated(configs, locale=locale)
        return validated_configs

    def configure(
        self,
        configs: list[MultiStreamRuleConfig],
        *,
        locale: str | None = None,
    ) -> list[MultiStreamRuleConfig]:
        """全量校验并原子热重载跨摄像头规则列表（校验失败不影响当前运行中的规则）。"""
        validated_entries, validated_configs = self._build_validated(configs, locale=locale)

        # 2) 原子切换生效规则表（保留禁用态配置供前端管理展示，但运行期跳过执行）
        self._bind_multi_rule_contexts(validated_entries)
        with self._lock:
            self._rules = validated_entries
        if self._rule_state_hub is not None:
            self._rule_state_hub.clear_scope("multi")
        return validated_configs

    def _bind_multi_rule_contexts(self, entries: dict[str, _RegisteredMultiRule]) -> None:
        """为声明了 `bind_context(ctx)` 的跨摄像头规则注入异步二次推理上下文。"""
        dispatcher = self._inference_dispatcher
        if dispatcher is None:
            return
        for reg in entries.values():
            if reg.instance is None:
                continue
            bind_fn = getattr(reg.instance, "bind_context", None)
            if not callable(bind_fn):
                continue

            def _make_submit(rule_cfg: MultiStreamRuleConfig) -> Any:
                def _submit(
                    service_id: str,
                    packets: list[Any],
                    on_result: Any,
                    dedup_key: str | None,
                ) -> bool:
                    last_pkt = packets[-1]

                    def _on_alerts(alerts: list[AlgoAlert]) -> None:
                        with self._lock:
                            snap = self._latest.get(last_pkt.stream_id)
                        if snap is None:
                            from cv_stream_base.core.pipeline.models import AlgoResult

                            snap = FrameInferenceSnapshot(
                                stream_id=last_pkt.stream_id,
                                stream_name=last_pkt.stream_id,
                                frame_id=last_pkt.frame_id,
                                mono_ts=float(last_pkt.extra.get("capture_mono_ts", 0.0)),
                                wall_ts=last_pkt.capture_ts,
                                result=AlgoResult(),
                            )
                        for alert in alerts:
                            self._dispatch_alert(rule_cfg, snap, alert)

                    return dispatcher.submit(
                        SecondaryInferenceRequest(
                            service_id=service_id,
                            packets=packets,
                            on_result=on_result,
                            on_alerts=_on_alerts,
                            dedup_key=dedup_key or f"multi:{rule_cfg.rule_id}:{uuid.uuid4().hex[:6]}",
                        )
                    )

                return _submit

            bind_fn(RuleContext(_make_submit(reg.config)))

    def list_rules(self) -> list[dict[str, Any]]:
        """返回当前已生效的跨摄像头规则配置列表（供管理接口查询）。"""
        with self._lock:
            return [entry.config.model_dump() for entry in self._rules.values()]

    def remove_stream(self, stream_id: str) -> None:
        """某路流停止或删除时清理其缓存快照，避免旧快照误触发联合规则。"""
        with self._lock:
            self._latest.pop(stream_id, None)

    def publish(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        """接收单路管线的最新推理快照并执行所有关联的跨摄像头联合规则。"""
        pending: list[tuple[MultiStreamRuleConfig, AlgoAlert]] = []
        pending_states: list[RuleStateSnapshot] = []
        with self._lock:
            if not self._rules:
                return []
            # 1) 始终剥离多 MB 的 rendered_image；仅当存在声明 requires_frame=True 的活跃跨流规则时保留原始 frame
            matching_rules = [
                reg
                for reg in self._rules.values()
                if reg.instance is not None and reg.config.enabled and snapshot.stream_id in reg.config.stream_ids
            ]
            keep_frame = any(bool(getattr(reg.instance, "requires_frame", False)) for reg in matching_rules)
            stripped_result = (
                replace(snapshot.result, rendered_image=None)
                if snapshot.result.rendered_image is not None
                else snapshot.result
            )
            stored_snapshot = replace(
                snapshot,
                result=stripped_result,
                frame=snapshot.frame if keep_frame else None,
            )
            self._latest[snapshot.stream_id] = stored_snapshot
            latest_view = dict(self._latest)

        # 2) 在锁外逐条执行规则并隔离单条规则异常，同时用每条规则专属锁串行化其内部状态更新
        for reg in matching_rules:
            if reg.instance is None:
                continue
            try:
                with reg.lock:
                    alerts = reg.instance.evaluate(
                        latest_view,
                        trigger_stream_id=snapshot.stream_id,
                        stream_ids=reg.config.stream_ids,
                    )
                    pending.extend((reg.config, alert) for alert in alerts)
                    if self._rule_state_hub is not None:
                        get_state_fn = getattr(reg.instance, "get_state_snapshot", None)
                        if callable(get_state_fn):
                            rule_state = get_state_fn()
                            if isinstance(rule_state, RuleStateSnapshot):
                                if not rule_state.owner_id:
                                    rule_state = replace(
                                        rule_state,
                                        owner_id=reg.config.rule_id,
                                        stream_ids=list(reg.config.stream_ids),
                                    )
                                pending_states.append(rule_state)
            except Exception as exc:
                if self._log is not None:
                    self._log.dev_error(
                        f"Multi-stream rule {reg.config.rule_id} ({reg.config.rule}) evaluation failed",
                        exc=exc,
                        rule_id=reg.config.rule_id,
                        rule=reg.config.rule,
                        stream_id=snapshot.stream_id,
                    )

        # 3) 派发状态机快照、日志与异步事件入库
        if self._rule_state_hub is not None:
            for rule_state in pending_states:
                self._rule_state_hub.publish(rule_state)
        for rule_cfg, alert in pending:
            self._dispatch_alert(rule_cfg, snapshot, alert)

        return [alert for _, alert in pending]

    def _dispatch_alert(
        self,
        rule_cfg: MultiStreamRuleConfig,
        snapshot: FrameInferenceSnapshot,
        alert: AlgoAlert,
    ) -> None:
        detail = {"rule_id": rule_cfg.rule_id, "rule_name": rule_cfg.name, **alert.detail}
        voice_dict = (
            alert.voice.to_dict(
                fallback_text=(t(alert.voice.text_key, **alert.voice.text_params) if alert.voice.text_key else "")
            )
            if alert.voice is not None
            else None
        )
        entry = None
        if self._log is not None:
            stream_log = self._log.bind(stream_id=snapshot.stream_id)
            r_name = rule_cfg.name or rule_cfg.rule
            related = list(rule_cfg.stream_ids)
            if alert.level == "ERROR":
                entry = stream_log.biz_error(
                    alert.message,
                    message_key=alert.message_key,
                    message_params=alert.message_params,
                    context=detail,
                    frame_id=snapshot.frame_id,
                    voice=voice_dict,
                    rule_id=rule_cfg.rule_id,
                    rule_name=r_name,
                    rule_scope="multi",
                    related_stream_ids=related,
                )
            elif alert.level == "WARNING":
                entry = stream_log.biz_warning(
                    alert.message,
                    message_key=alert.message_key,
                    message_params=alert.message_params,
                    context=detail,
                    frame_id=snapshot.frame_id,
                    voice=voice_dict,
                    rule_id=rule_cfg.rule_id,
                    rule_name=r_name,
                    rule_scope="multi",
                    related_stream_ids=related,
                )
            else:
                entry = stream_log.biz_info(
                    alert.message,
                    message_key=alert.message_key,
                    message_params=alert.message_params,
                    context=detail,
                    frame_id=snapshot.frame_id,
                    voice=voice_dict,
                    rule_id=rule_cfg.rule_id,
                    rule_name=r_name,
                    rule_scope="multi",
                    related_stream_ids=related,
                )

        # 跨流联合告警或带 outcome 的统计事件优先通过 LogHub 异步队列归档至 SQLite events 表
        if alert.outcome is not None or alert.level in ("WARNING", "ERROR"):
            summary = (
                entry.message
                if entry is not None
                else (t(alert.message_key, **alert.message_params) if alert.message_key else alert.message)
            )
            resolved_station = (
                self._station_resolver(snapshot.stream_id) if self._station_resolver is not None else snapshot.stream_id
            )
            record_fn = getattr(self._log_hub, "record_event", None) if self._log_hub is not None else None
            if callable(record_fn):
                record_fn(
                    stream_id=snapshot.stream_id,
                    event_type=f"multi_rule:{rule_cfg.rule}",
                    level=alert.level,
                    summary=summary,
                    detail=detail,
                    station_id=resolved_station,
                    outcome=alert.outcome,
                )
            elif self._db is not None:
                self._db.insert_event(
                    stream_id=snapshot.stream_id,
                    event_type=f"multi_rule:{rule_cfg.rule}",
                    level=alert.level,
                    summary=summary,
                    detail=detail,
                    station_id=resolved_station,
                    outcome=alert.outcome,
                )
