from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from cv_stream_base.core.i18n import t


@dataclass(frozen=True, slots=True)
class StateNodeSpec:
    """后处理状态机单个节点声明（支持线性 SOP、条件分支与跨摄像头步骤标注）。"""

    id: str
    label_key: str
    kind: Literal["start", "normal", "end", "error"] = "normal"
    camera_hint: str | None = None

    def localize(self, locale: str | None = None) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": t(self.label_key, locale=locale),
            "label_key": self.label_key,
            "kind": self.kind,
            "camera_hint": self.camera_hint,
        }


@dataclass(frozen=True, slots=True)
class StateTransitionSpec:
    """状态机有向流转边声明（支持顺序推进、条件分支与异常回退）。"""

    from_id: str
    to_id: str
    label_key: str | None = None
    kind: Literal["forward", "branch", "rollback"] = "forward"

    def localize(self, locale: str | None = None) -> dict[str, Any]:
        return {
            "from_id": self.from_id,
            "to_id": self.to_id,
            "label": t(self.label_key, locale=locale) if self.label_key else None,
            "label_key": self.label_key,
            "kind": self.kind,
        }


@dataclass(frozen=True, slots=True)
class StateMachineSpec:
    """
    后处理规则状态机拓扑声明：
    - 线性流程可省略 transitions，自动按 nodes 顺序串联；
    - 复杂动作流可显式声明 branch / rollback 边，前端自动切换为分层 DAG 渲染。
    """

    nodes: tuple[StateNodeSpec, ...]
    transitions: tuple[StateTransitionSpec, ...] = ()

    def resolved_transitions(self) -> tuple[StateTransitionSpec, ...]:
        if self.transitions:
            return self.transitions
        return tuple(
            StateTransitionSpec(from_id=self.nodes[i].id, to_id=self.nodes[i + 1].id, kind="forward")
            for i in range(len(self.nodes) - 1)
        )

    def is_linear(self) -> bool:
        if not self.nodes:
            return False
        node_ids = [node.id for node in self.nodes]
        node_set = set(node_ids)
        if len(node_set) != len(node_ids):
            return False
        edges = self.resolved_transitions()
        if any(edge.kind != "forward" for edge in edges):
            return False
        out_next: dict[str, str] = {}
        in_degree: dict[str, int] = {nid: 0 for nid in node_ids}
        for edge in edges:
            if edge.from_id not in node_set or edge.to_id not in node_set:
                return False
            if edge.from_id == edge.to_id or edge.from_id in out_next:
                return False
            out_next[edge.from_id] = edge.to_id
            in_degree[edge.to_id] += 1
            if in_degree[edge.to_id] > 1:
                return False
        roots = [nid for nid, deg in in_degree.items() if deg == 0]
        if len(roots) != 1:
            return False
        visited: set[str] = set()
        curr: str | None = roots[0]
        while curr is not None:
            if curr in visited:
                return False
            visited.add(curr)
            curr = out_next.get(curr)
        return len(visited) == len(node_ids)

    def localize(self, locale: str | None = None) -> dict[str, Any]:
        edges = self.resolved_transitions()
        return {
            "is_linear": self.is_linear(),
            "nodes": [node.localize(locale) for node in self.nodes],
            "transitions": [edge.localize(locale) for edge in edges],
        }


@dataclass(slots=True)
class RuleStateSnapshot:
    """单条后处理规则的实时状态机快照（单流/跨流通用）。"""

    scope: Literal["single", "multi"]
    owner_id: str  # 单流为 stream_id，跨流为 multi_rule.rule_id
    rule_name: str
    rule_label_key: str
    stream_ids: list[str]
    current_state: str
    visited_states: list[str]
    status: Literal["idle", "active", "completed", "fault"] = "active"
    binding_index: int = 0
    entered_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cycle_count: int = 0
    detail: str = ""
    detail_key: str | None = None
    detail_params: dict[str, Any] = field(default_factory=dict)

    @property
    def state_key(self) -> str:
        return f"{self.scope}:{self.owner_id}:{self.rule_name}:{self.binding_index}"

    def fingerprint(self) -> tuple[Any, ...]:
        """用于变更去重的核心指纹（忽略仅更新时间戳的稳态帧）。"""
        return (
            self.current_state,
            tuple(self.visited_states),
            self.status,
            self.cycle_count,
            self.detail,
            self.detail_key,
            tuple(sorted(self.detail_params.items())),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_key": self.state_key,
            "scope": self.scope,
            "owner_id": self.owner_id,
            "rule_name": self.rule_name,
            "binding_index": self.binding_index,
            "rule_label_key": self.rule_label_key,
            "stream_ids": list(self.stream_ids),
            "current_state": self.current_state,
            "visited_states": list(self.visited_states),
            "status": self.status,
            "entered_at": self.entered_at,
            "updated_at": self.updated_at,
            "cycle_count": self.cycle_count,
            "detail": self.detail,
            "detail_key": self.detail_key,
            "detail_params": dict(self.detail_params),
        }


@dataclass(frozen=True, slots=True)
class RuleStateEvent:
    """推送给 SSE 订阅者的状态机增量/全量事件。"""

    event_type: Literal["rule_state", "rule_state_snapshot"]
    payload: dict[str, Any] | list[dict[str, Any]]


class RuleStateHub:
    """
    全局后处理状态机中心：
    1) 线程安全地维护所有活跃单流/跨流规则的最新状态快照（支持刷新页面瞬间恢复）；
    2) 基于指纹去重，仅在状态跃迁或异常时通过异步队列广播给 SSE 订阅者，稳态帧零流量。
    """

    def __init__(self, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._lock = threading.RLock()
        self._snapshots: dict[str, RuleStateSnapshot] = {}
        self._fingerprints: dict[str, tuple[Any, ...]] = {}
        self._subscribers: dict[asyncio.Queue[RuleStateEvent], asyncio.AbstractEventLoop] = {}

    def publish(self, snapshot: RuleStateSnapshot) -> bool:
        """发布最新状态快照；若与上次指纹完全一致则跳过广播，返回是否触发了实际推送。"""
        key = snapshot.state_key
        fp = snapshot.fingerprint()
        with self._lock:
            prev_fp = self._fingerprints.get(key)
            self._snapshots[key] = snapshot
            if prev_fp == fp:
                return False
            self._fingerprints[key] = fp
            event = RuleStateEvent(event_type="rule_state", payload=snapshot.to_dict())
            subscribers = list(self._subscribers.items())
            self._broadcast(subscribers, event)
        return True

    def clear_owner(self, scope: Literal["single", "multi"], owner_id: str) -> None:
        """流停止/规则热重载时清理指定归属者的陈旧快照，并向前端推送最新全量快照。"""
        prefix = f"{scope}:{owner_id}:"
        with self._lock:
            removed = [k for k in self._snapshots if k.startswith(prefix)]
            if not removed:
                return
            for key in removed:
                self._snapshots.pop(key, None)
                self._fingerprints.pop(key, None)
            all_items = [snap.to_dict() for snap in self._snapshots.values()]
            subscribers = list(self._subscribers.items())
            self._broadcast(subscribers, RuleStateEvent(event_type="rule_state_snapshot", payload=all_items))

    def clear_scope(self, scope: Literal["single", "multi"]) -> None:
        """清理整个作用域（如跨摄像头规则全量热重载前），并同步最新全量快照。"""
        prefix = f"{scope}:"
        with self._lock:
            removed = [k for k in self._snapshots if k.startswith(prefix)]
            if not removed:
                return
            for key in removed:
                self._snapshots.pop(key, None)
                self._fingerprints.pop(key, None)
            all_items = [snap.to_dict() for snap in self._snapshots.values()]
            subscribers = list(self._subscribers.items())
            self._broadcast(subscribers, RuleStateEvent(event_type="rule_state_snapshot", payload=all_items))

    def list_snapshots(self, *, stream_id: str | None = None) -> list[dict[str, Any]]:
        """返回当前所有（或指定摄像头关联的）活跃状态机快照。"""
        with self._lock:
            items = list(self._snapshots.values())
        if stream_id:
            items = [s for s in items if s.owner_id == stream_id or stream_id in s.stream_ids]
        return [s.to_dict() for s in items]

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[RuleStateEvent]:
        queue: asyncio.Queue[RuleStateEvent] = asyncio.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._subscribers[queue] = loop
        return queue

    def unsubscribe(self, queue: asyncio.Queue[RuleStateEvent]) -> None:
        with self._lock:
            self._subscribers.pop(queue, None)

    @staticmethod
    def _enqueue_drop_oldest(queue: asyncio.Queue[RuleStateEvent], event: RuleStateEvent) -> None:
        if queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(event)

    def _broadcast(
        self,
        subscribers: list[tuple[asyncio.Queue[RuleStateEvent], asyncio.AbstractEventLoop]],
        event: RuleStateEvent,
    ) -> None:
        for queue, loop in subscribers:
            if loop.is_closed():
                continue
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._enqueue_drop_oldest, queue, event)
