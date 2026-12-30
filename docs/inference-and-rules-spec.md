# 算法客户端与后处理规则扩展规范

> **文档定位**：面向二次开发工程师与 AI 编程助手，系统说明 `inference/`（无状态推理驱动）与 `rules/`（有状态后处理规则）的插件化扩展架构、运行时热切换机制、三层模式兼容契约与可直接落地的代码模板。

---

## 1. 整体架构与职责边界

本项目采用**「无状态推理 + 有状态后处理 + 图层化渲染」**三段解耦架构：

```mermaid
flowchart LR
    Ingest["RtspStream<br/>(FramePacket)"] --> Proxy["ManagedInferenceProxy"]
    Proxy -->|"acquire_runtime()"| Reg["InferenceServiceRegistry<br/>(service_id 独立算力池)"]
    Reg --> Client["InferenceClient<br/>(无状态单帧推理)"]
    Client -->|"AlgoResult"| Map["apply_display_map()<br/>(驱动内聚 DISPLAY_MAP)"]
    Map -->|"FrameInferenceSnapshot"| Single["StreamRule 链<br/>(单流时序 / FSM)"]
    Map -->|"FrameInferenceSnapshot"| Coord["RuleCoordinator<br/>(MultiStreamRule 跨流联动)"]
    Single --> Alerts["AlgoAlert + VoicePayload"]
    Coord --> Alerts
    Single -->|"RuleStateSnapshot"| Hub["RuleStateHub -> SSE"]
    Map -->|"AlgoResult"| Render["FrameRenderer<br/>(OverlayLayer 组合)"]
```

### 核心设计原则

1. **推理无状态，规则有状态**：
   - `inference/` 只负责单帧输入输出编解码（`FramePacket -> AlgoResult`），严禁在客户端内部维护跨帧滑窗或直接发业务告警。
   - `rules/` 统一承接滑窗防抖（`SlidingWindowCounter`）、状态机（FSM）、跨摄像头时间对齐与语音播报（`VoicePayload`）。
2. **Protocol 鸭子类型（无需继承基类）**：
   - 新组件只要实现对应 `Protocol` 的方法签名即可接入，无需继承特定父类。
3. **Spec 声明式注册 + 前端零硬编码**：
   - 通过 `InferenceSpec` / `RuleSpec` 绑定 Pydantic `params_model` 与 `i18n_field_extra()`；`GET /api/streams/meta` 自动下发多语言 JSON Schema，前端 `DynamicParamsForm.tsx` 自动渲染表单。
4. **物理算力严格隔离**：
   - 多个同类算法服务以独立 `service_id` 注册在 `InferenceServiceRegistry`，不做跨节点自动故障转移；摄像头通过 `ManagedInferenceProxy` 实现零重启热切换。

---

## 2. 扩展点速查表

| 扩展目标 | 需实现的 Protocol | 元信息容器 | 注册表 / 注入点 |
| --- | --- | --- | --- |
| **算法驱动（单帧推理）** | `InferenceClient`（`process` / `close`） | `InferenceSpec` | `BUILTIN_INFERENCE_SPECS`（或 `create_app(extra_inferences=...)`） |
| **单流后处理规则** | `StreamRule`（`evaluate` / `reset`，可选 `get_state_snapshot`） | `RuleSpec(scope="single", ...)` | `BUILTIN_SINGLE_RULE_SPECS` |
| **跨摄像头联动规则** | `MultiStreamRule`（`evaluate` / `reset`） | `RuleSpec(scope="multi", ...)` | `BUILTIN_MULTI_RULE_SPECS` |
| **画面叠加图层** | `OverlayLayer`（`draw`） | — | `FrameRenderer(layers=[...])` |

---

## 3. 核心机制详解

### 3.1 `ManagedInferenceProxy` 零重启热切换与安全退役

- **动态解析**：`StreamPipeline` 持有轻量代理 [ManagedInferenceProxy](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/inference/registry.py#L146-L171)，每次推理通过 `acquire_runtime(service_id)` 获取当前激活的 `(client, display_map)`。更新服务端点、超时或参数时，`InferenceServiceRegistry.configure()` 仅替换底层实例，下一帧立即生效，不中断 RTSP/FFmpeg。
- **并发与安全回收**：`acquire_runtime()` 在进入前递增 `entry.in_flight` 并**在释放全局 `_lock` 与 `entry.lock` 之后再 `yield`**（严禁持锁执行网络 I/O）；旧服务实例在 `in_flight == 0` 且标记 `retired=True` 后才调用 `client.close()` 释放连接池。

### 3.2 驱动内聚展示字典（`DISPLAY_MAP`）

- 类别/状态的中英文展示文案与边框色属于驱动与算法契约，通过 `dict[str, DisplaySpec]` 就近定义在驱动旁（如 [mock_client.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/inference/mock_client.py)），**禁止**暴露到 SQLite 配置表或前端表单。
- `ManagedInferenceProxy` 在推理返回后自动调用 `apply_display_map()`，填充 `Detection.display_label`、`display_state` 与 `color`（状态色优先级高于类别色）。规则层始终按原始 `label` / `state` 匹配，按 `display_text` 生成告警。

### 3.3 三层模式兼容契约（`output_mode` vs `supported_modes`）

每个 `InferenceSpec` 必须声明 `output_mode: Literal["json", "image"]`，每个 `RuleSpec` 必须声明 `supported_modes: tuple[Literal["json", "image"], ...]`：
1. **后端元信息**：`GET /api/streams/meta` 下发驱动 `output_mode` 与规则 `supported_modes`。
2. **前端配置守卫**：配置界面按当前选中推理服务的 `output_mode` 自动过滤不兼容规则并提示。
3. **后端保存强校验**：[PipelineManager](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/pipeline/manager.py) 在新增/修改摄像头、批量导入及热更新服务池时校验单流与跨流规则兼容性，冲突时返回 `400 BAD_REQUEST`。

---

## 4. 实战模板：扩展算法客户端

在 [backend/src/cv_stream_base/inference/](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/inference/__init__.py) 下新建模块（如 `helmet_driver.py`）：

```python
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from cv_stream_base.config import validate_http_url
from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.inference.base import DisplaySpec


class HelmetParams(BaseModel):
    endpoint: str = Field(
        default="http://127.0.0.1:9100/infer",
        json_schema_extra=i18n_field_extra("api.inference.http_url_title", "api.inference.http_url_desc"),
    )
    conf_threshold: float = Field(
        default=0.5,
        ge=0.05,
        le=0.99,
        json_schema_extra=i18n_field_extra("api.inference.helmet_conf_title", "api.inference.helmet_conf_desc"),
    )

    @field_validator("endpoint")
    @classmethod
    def _check_endpoint(cls, value: str) -> str:
        return validate_http_url(value)


HELMET_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "person": DisplaySpec(labels={"zh-CN": "人员", "en-US": "Person"}, color="#2ecc40"),
    "no_helmet": DisplaySpec(labels={"zh-CN": "未戴安全帽", "en-US": "No Helmet"}, color="#ff4136"),
}


class HelmetClient:
    """无状态单帧推理客户端：只返回原始 label/state，展示文案由 ManagedInferenceProxy 统一映射。"""

    def __init__(self, params: dict[str, Any]) -> None:
        self._cfg = HelmetParams.model_validate(params)

    def process(self, packet: FramePacket) -> AlgoResult:
        # 调用本地 SDK / gRPC / HTTP 获取原始检测结果
        detections = [
            Detection(bbox=(10, 20, 110, 220), label="person", state="no_helmet", score=0.92, is_alert=True)
        ]
        return AlgoResult(detections=detections)

    def close(self) -> None:
        # 释放连接池或底层 SDK 句柄
        return None
```

然后在 [inference/__init__.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/inference/__init__.py) 的 `BUILTIN_INFERENCE_SPECS` 中登记：

```python
"helmet_detector": InferenceSpec(
    name="helmet_detector",
    label_key="api.inference.helmet_label",
    description_key="api.inference.helmet_desc",
    params_model=HelmetParams,
    factory=lambda params: HelmetClient(params),
    output_mode="json",
    display_map=HELMET_DISPLAY_MAP,
),
```

> [!TIP]
> 若作为外部包嵌入本基座而不改源码，也可在启动时通过 `create_app(extra_inferences={"custom_driver": my_factory})` 注入额外客户端工厂。

---

## 5. 实战模板：扩展后处理规则与叠加图层

### 5.1 单流 / 跨流规则

在 `backend/src/cv_stream_base/rules/` 中编写参数类与规则类，并登记到 [rules/__init__.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/rules/__init__.py) 的 `BUILTIN_SINGLE_RULE_SPECS` 或 `BUILTIN_MULTI_RULE_SPECS`：

```python
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.pipeline.models import AlgoAlert, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot
from cv_stream_base.rules.temporal import SlidingWindowCounter


class LoiteringParams(BaseModel):
    min_consecutive_frames: int = Field(
        default=5,
        ge=1,
        le=300,
        json_schema_extra=i18n_field_extra("api.rule.consecutive_min_title", "api.rule.consecutive_min_desc"),
    )
    cooldown_sec: float = Field(
        default=10.0,
        ge=0.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra("api.rule.cooldown_title", "api.rule.cooldown_desc"),
    )


class LoiteringRule:
    """单流时序防抖规则示例：满足条件时同时产出业务告警与结构化语音载荷。"""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = LoiteringParams.model_validate(params or {})
        self._counter = SlidingWindowCounter(
            min_consecutive=cfg.min_consecutive_frames,
            window_size=max(cfg.min_consecutive_frames, 5),
            min_hits_in_window=cfg.min_consecutive_frames,
            cooldown_sec=cfg.cooldown_sec,
        )

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        matched = next((d for d in snapshot.result.detections if d.is_alert), None)
        if not self._counter.record(matched is not None, now_mono=snapshot.mono_ts) or matched is None:
            return []
        return [
            AlgoAlert(
                message_key="log.biz.rule_consecutive_alert",
                message_params={"label": matched.display_text, "frames": self._counter.consecutive_hits, "confidence": f"{matched.score:.0%}"},
                level="WARNING",
                voice=VoicePayload(
                    text_key="log.voice.rule_consecutive_alert",
                    text_params={"stream": snapshot.stream_name or snapshot.stream_id, "label": matched.display_text},
                    priority="high",
                    dedup_key=f"{snapshot.stream_id}:loitering:{matched.label}",
                ),
            )
        ]

    def reset(self) -> None:
        self._counter.reset()
```

注册到 `BUILTIN_SINGLE_RULE_SPECS`：

```python
"loitering": RuleSpec(
    name="loitering",
    scope="single",
    label_key="api.rule.loitering_label",
    description_key="api.rule.loitering_desc",
    params_model=LoiteringParams,
    factory=lambda params: LoiteringRule(params),
    supported_modes=("json",),
    # 若需工作流状态图，附加 state_machine=YOUR_STATE_MACHINE 并实现 get_state_snapshot()
),
```

- **跨摄像头规则**：实现 `MultiStreamRule`（`evaluate(snapshots, *, trigger_stream_id, stream_ids)`），注册时设 `scope="multi"` 并放入 `BUILTIN_MULTI_RULE_SPECS`；`RuleCoordinator` 会按配置自动过滤各流快照并剥离 `rendered_image` 节省内存。
- **合规 / 不合规统计打标（`AlgoAlert.outcome`）**：任何单流或跨流规则在返回的 `AlgoAlert` 中设置 `outcome="compliant"` 或 `outcome="non_compliant"` 即可自动进入 SQLite `events` 表与「数据统计」看板（`outcome=None` 仅作过程日志，不计入统计）；入库瞬间自动根据摄像头 `station_id`（缺省回退 `stream_id`）及工位班次冻结 `biz_date`、`shift_id`、`shift_name`。
- **可视化状态机**：若单流/跨流规则需要前端展示进度条或 DAG 状态图，附加 `state_machine=StateMachineSpec(...)` 并实现 `get_state_snapshot()`，详见 [API 契约与状态机扩展规范](./api-and-fsm-spec.md)。
- **零侵入参考示例包（`demos/`）**：[backend/src/cv_stream_base/demos/](../backend/src/cv_stream_base/demos/README.md) 提供了经 `create_app()` 注入的完整参考（4 个场景驱动、单工位双视角与四路全串联跨工位联合 FSM、无状态 `OverlayLayer`、`http_server_example.py` 及 14 天历史统计播种器），支持 `CV_ENABLE_DEMOS=false` 一键关闭或整目录删除。

### 5.2 自定义画面叠加图层（`OverlayLayer`）

实现 [OverlayLayer](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/pipeline/renderer.py#L118-L133) 协议并通过 `FrameRenderer(layers=[...])` 组合注入：

```python
import cv2
import numpy as np

from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult
from cv_stream_base.core.pipeline.renderer import BBoxLayer, FrameRenderer, HudLayer


class RoiFenceLayer:
    def draw(
        self,
        canvas: np.ndarray,
        packet: FramePacket,
        result: AlgoResult,
        *,
        stream_name: str = "",
    ) -> None:
        cv2.rectangle(canvas, (40, 40), (320, 240), (0, 215, 255), 2)


renderer = FrameRenderer(layers=[RoiFenceLayer(), BBoxLayer(), HudLayer()])
```

---

## 6. 多帧 / 多视角批量推理与异步二次复核（2.0 扩展原语）

为支持「单路攒 N 帧时序推理」「多摄像头同期画面联合推理」「轻量小模型初筛 -> 规则触发 -> 重型二阶段模型/VLM 异步复核」，基座在高速单帧主干道旁提供了 3 个正交扩展点（老规则与单帧驱动零侵入）：

1. **`BatchInferenceClient.process_batch(packets)` & `registry.infer(service_id, packets)`**（[base.py](../backend/src/cv_stream_base/inference/base.py)、[registry.py](../backend/src/cv_stream_base/inference/registry.py)）
   - 算法客户端可选实现 `process_batch(packets: Sequence[FramePacket]) -> AlgoResult`；未实现时自动回退为调用最后一帧 `process(packets[-1])`。
   - 统一通过 `InferenceServiceRegistry.infer()` 调用，自动享有共享连接池、熔断器、热切换、在途引用计数与 `DISPLAY_MAP` 翻译。
2. **`FrameInferenceSnapshot.frame` 只读帧引用与零浪费守卫**（[models.py](../backend/src/cv_stream_base/rules/models.py)、[coordinator.py](../backend/src/cv_stream_base/rules/coordinator.py)）
   - 单流规则直接零拷贝读取 `snapshot.frame`；
   - 跨流规则须显式声明类属性 `requires_frame = True`，`RuleCoordinator` 才会为其保留各路最新 `frame`（普通跨流规则自动剥离 `frame=None` 避免常驻内存膨胀）。
3. **`RuleContext` & `AsyncInferenceDispatcher`**（[dispatcher.py](../backend/src/cv_stream_base/inference/dispatcher.py)）
   - 规则实现 `bind_context(ctx: RuleContext)` 后即可调用 `ctx.submit_inference(service_id=..., packets=..., on_result=..., dedup_key=...)` 非阻塞派发后台复核；
   - 提交前自动复制 `packet.image` 隔离线程缓冲，内置 `max_pending` 背压丢弃、`dedup_key` 在途去重与异常隔离，绝不阻塞 `StreamPipeline` 主推流线程。
   - 完整参考示例见 [demos/drivers.py](../backend/src/cv_stream_base/demos/drivers.py)（`demo_multiframe_verify`）与 [demos/rules.py](../backend/src/cv_stream_base/demos/rules.py)（`demo_temporal_cascade` / `demo_multiview_verify`）。

---

## 7. 新增组件验收清单

1. **双语词条同步**：所有 `label_key`、`description_key`、`title_key` 及告警 `message_key` / `text_key` 同步写入 `zh-CN.json` 与 `en-US.json`（三段式 `<layer>.<domain>.<id>` 命名）。
2. **静态与门禁校验**：执行 `make check-backend`，确保 `ruff`、`pyright` 以及 `test_i18n.py` 等全量测试通过。
