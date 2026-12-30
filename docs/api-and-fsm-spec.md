# REST / SSE 接口契约与状态机（FSM）扩展规范

> **文档定位**：为新接手的开发者与 AI 编程助手提供**统一响应信封与异常处理契约、全站接口权限矩阵、SSE 多路事件协议、以及工作流状态机（FSM）规则扩展契约**的精炼速查。

---

## 1. 2xx 裸 JSON、统一错误信封与 `X-Request-Id`（`api/responses.py`）

### 1.1 标准 HTTP 响应契约

所有 REST 接口采用现代 HTTP 分工：**状态码表达成败，响应头传递 `X-Request-Id`，2xx 直接返回裸 JSON 业务对象，仅 4xx/5xx 返回统一错误信封**：

- **成功响应（HTTP `2xx`）**：直接返回业务对象（如 `{"items": [...]}`、`{"ok": true}`），配合 FastAPI `response_model` 生成完整 OpenAPI schema。
- **失败响应（HTTP `4xx / 5xx`）**：保留真实 HTTP 状态码，返回 `{ "code": string, "message": string, "trace_id": string | null, "data": any }`：
  ```json
  { "code": "STREAM_NOT_FOUND", "message": "未找到视频流：cam_01", "trace_id": "a1b2c3d4e5f6", "data": null }
  ```
- **全链路追踪头 `X-Request-Id`**：中间件自动透传安全的客户端 `X-Request-Id`（`[A-Za-z0-9._-]{1,64}`）或生成 12 位 ID 并写入响应头；CORS 已通过 `expose_headers` 暴露该响应头，错误信封的 `trace_id` 与 500 故障日志复用同一 ID。

### 1.2 语义错误码表（`ApiCode`）

| `code` | 典型 HTTP | 触发场景 |
| --- | :---: | --- |
| `OK` | `200` | 请求成功 |
| `AUTH_UNAUTHORIZED` | `401` | API Token 缺失或无效 |
| `BAD_REQUEST` | `400` | 业务校验/前置条件不满足（如服务被引用、模式不兼容、非法日期） |
| `VALIDATION_ERROR` | `422` | Pydantic 请求校验失败，`data.errors` 附带字段级明细 |
| `STREAM_NOT_FOUND` | `404` | 指定 `stream_id` 不存在 |
| `STREAM_ALREADY_EXISTS` | `409` | 新增摄像头时 `stream_id` 已存在 |
| `RESOURCE_NOT_FOUND` | `404` | 未知路由或日志文件不存在 |
| `METHOD_NOT_ALLOWED` | `405` | HTTP 方法不支持 |
| `RATE_LIMITED` | `429` | RTSP 探测并发超限（>8） |
| `SSE_SUBSCRIBER_LIMIT` | `503` | SSE 并发订阅数超限（>64） |
| `E-SYS-001` | `500` | 未捕获的后端异常兜底（自动脱敏写入 `LogHub` 并生成 `data.trace_id`，绝不泄露原始堆栈） |

> [!NOTE]
> **非 JSON 例外端点**：`GET /api/metrics`（Prometheus 纯文本）、`GET /api/logs/biz/stream`（SSE 事件流）、`GET /api/logs/biz/download`（文件流）**成功时**保持原生流/文本格式；**失败时**（`401 / 400 / 404 / 503`）仍由全局异常处理器返回统一 JSON 错误信封。

---

## 2. 鉴权契约与接口权限矩阵

### 鉴权规则（`api/deps.py`）

- 环境变量 `CV_API_TOKEN`（兼容别名 `CV_SERVER_API_TOKEN`）为空串时**关闭鉴权**（本地开发开箱即用）；非空时强制启用恒定时间 UTF-8 比对（`hmac.compare_digest`）。
- **REST 接口（`verify_api_token`）**：仅接受 `X-API-Key: <token>` 或 `Authorization: Bearer <token>` 请求头，**拒绝** URL 查询参数 `?token=`（防日志/Referer 泄密）。
- **SSE 长连接（`verify_api_token_sse`）**：`EventSource` 原生不支持自定义请求头，仅 `/api/logs/biz/stream` 允许通过 `?token=<token>` 传递（前端 `useBizLogStore` 会在内存 `connectedUrl` 中剥离 `?token=`）。
- **语言协商**：所有接口支持 `Accept-Language` 请求头或 `?lang=zh-CN|en-US` 覆盖（`q<=0`、`NaN`、`Inf` 按 RFC 9110 拒接）。

### 全站端点速查表

| 分组 | 方法与路径 | 鉴权 | 核心说明 |
|---|---|---|---|
| **系统** | `GET /api/health` | 公开 | 探测 SQLite `SELECT 1`、`LogHub` 写线程与活跃管线数（不可用于校验 Token） |
| | `GET /api/auth/verify` | `verify_api_token` | 供前端服务器弹窗校验 API Token 有效性，返回 `{"ok": true}` |
| | `GET /api/metrics` | `verify_api_token` | 按指标族分组输出 Prometheus 0.0.4 文本指标 |
| **流与配置** | `GET /api/streams/meta` | `verify_api_token` | 返回驱动/单流/跨流规则 Schema（含 `state_machine` 拓扑）、编码器列表 |
| | `GET /api/streams` / `GET /api/streams/{id}` | `verify_api_token` | 列出流摘要或单流脱敏运行态 |
| | `POST /api/streams` / `PUT /api/streams/{id}` | `verify_api_token` | 创建或热更新流配置（`PUT` 经 `model_validate` 复核路径 `stream_id`） |
| | `DELETE /api/streams/{id}` | `verify_api_token` | 停流并删除配置（先删库再清理内存） |
| | `POST /api/streams/{id}/restart` / `stop` | `verify_api_token` | 重启（校验 `enabled=True`）或停止单路管线 |
| | `POST /api/streams/probe` | `verify_api_token` | RTSP 连通探测（并发上限 8；传 `stream_id` 可还原已存脱敏密码） |
| | `GET /api/streams/export` | `verify_api_token` | 导出全量配置；默认 `sanitize_password=true`（传 `false` 会记 `biz_warning` 审计） |
| | `POST /api/streams/import` | `verify_api_token` | 批量导入（`replace=true` 先全量校验与 upsert 再清理旧流，防失败丢数） |
| | `GET` / `PUT /api/streams/services` | `verify_api_token` | 服务池查询（敏感 `headers` 脱敏为 `***`）与原子热更新（DB 失败自动回滚） |
| | `GET /api/streams/rules/states` | `verify_api_token` | 返回当前所有活跃单流与跨摄像头状态机快照 |
| | `GET` / `PUT /api/streams/rules/multi` | `verify_api_token` | 跨摄像头联动规则查询与原子热更新 |
| **统计与班次** | `GET` / `PUT /api/stats/shifts` | `verify_api_token` | 查询或全量替换每工位班次配置（含 `_default` 全天兜底与重叠校验） |
| | `GET /api/stats/summary` | `verify_api_token` | 按日期、工位、班次聚合 KPI（合规/不合规/合规率）、趋势序列与工位汇总（`available_shifts` 随 `station_id` 联动过滤） |
| | `GET /api/stats/events` | `verify_api_token` | 分页下钻查询合规/不合规事件明细（支持 `outcome` 筛选与 `has_snapshot` 标识） |
| | `GET /api/stats/events/{event_id}/snapshot` | `verify_api_token` | 读取对应告警事件的抓拍取证图片（防路径穿越） |
| | `GET /api/stats/export.csv` | `verify_api_token` | 导出筛选结果为带 UTF-8 BOM 的 CSV（含公式注入转义） |
| **日志与事件** | `GET /api/logs/biz/stream` | `verify_api_token_sse` | 全局单连接 SSE（最大并发 64，超限 503），支持 `?stream_id=` 与 `?replay=` |
| | `GET /api/logs/biz/recent` / `dates` / `history` / `search` | `verify_api_token` | 内存缓冲/日期列表（仅 `YYYY-MM-DD`）/单天 JSONL/跨天检索（全部剥离历史 `voice`） |
| | `GET /api/logs/biz/download` | `verify_api_token` | 下载单日 `.log`/`.jsonl`（前端经 `downloadBizLogFile` 携带 `X-API-Key` + `Blob` 下载） |
| | `GET /api/logs/biz/events` | `verify_api_token` | 查询 SQLite `events` 业务告警存档 |

---

## 3. SSE 多路事件协议（`GET /api/logs/biz/stream`）

全局共用 1 条 SSE 连接，按事件名 `event:` 复用承载三类实时数据：

| `event:` 名称 | 触发时机 | 载荷与前端处理规则 |
|---|---|---|
| `biz_log` | 建连 `replay` 补发 + 实时新日志 | `BizLogEntry` JSON（含可选 `rule_id` / `rule_name` / `rule_scope` / `related_stream_ids`；跨流联合告警仅推 1 条，按 `stream_id` 或 `related_stream_ids` 多画面可见）。**`replay` 阶段强制剥离 `voice`**，前端 `useBizLogStore` 按 `entry.id` 去重并转交 `useVoiceStore` 播报 |
| `rule_state_snapshot` | 建连初始同步 + 停流/删流全量快照 | `{"items": RuleStateSnapshot[]}`。`RuleStateHub` 在锁内广播保序，前端 `useRuleStateStore.replaceAll()` 全量对齐 |
| `rule_state` | 状态机单步流转（节点/状态/轮次变化） | 单个 `RuleStateSnapshot` JSON。前端 `useRuleStateStore.upsert()` 校验 `updated_at` 单调性防乱序回退 |

> [!NOTE]
> 空闲超过 15 秒时服务端发送 `: keepalive\n\n` SSE 注释保活；Nginx 已对 `location = /api/logs/biz/stream` 单独设置 `proxy_buffering off;` 与 `proxy_read_timeout 3600s;`。

---

## 4. 工作流状态机（FSM）扩展契约

### 1) 后端声明静态拓扑与发射快照（`rules/state_machine.py`）

为单流或跨流规则挂载可视化状态机只需两步：

1. **定义 `StateMachineSpec`**：
   - `nodes`: `tuple[StateNodeSpec, ...]`（`id`、`label_key`、`kind: "start" | "normal" | "end" | "error"`）
   - `transitions`: `tuple[StateTransitionSpec, ...]`（`from_id`、`to_id`、`label_key`、`kind: "forward" | "branch" | "rollback"`；留空时自动按 `nodes` 顺序生成线性前向边）。
   - `is_linear()` 会严格校验单连通前向 DAG（唯一入度为 0 的起点、无环、无自环、无断链）。
2. **在 `BUILTIN_SINGLE_RULE_SPECS` / `BUILTIN_MULTI_RULE_SPECS` 中通过 `RuleSpec(..., state_machine=YOUR_SPEC)` 注册**，并在规则类上实现 `get_state_snapshot()` 返回 `RuleStateSnapshot`：
   - 唯一键规范：`state_key` 为 `"{scope}:{owner_id}:{rule_name}"`（`scope="single"` 时 `owner_id=stream_id`，`scope="multi"` 时 `owner_id=rule_id`）。
   - 状态枚举：`status` 取 `"active" | "completed" | "fault"`，停流或重载时分别由 `RuleStateHub.clear_owner()` / `clear_scope()` 清理。

### 2) 前端自动渲染机制（零硬编码）

前端无需针对新状态机规则写死界面：
1. `GET /api/streams/meta` 自动下发规则的 `state_machine`（已按 `Accept-Language` 翻译节点与边文案），存入 `useRuleStateStore.meta`。
2. `useBizLogStore` 收到 SSE `rule_state_snapshot` / `rule_state` 后实时更新 `useRuleStateStore.statesByKey`。
3. [fsmLayout.ts](file:///Users/whyxian/Developer/cv-stream-base/frontend/src/components/workflow/fsmLayout.ts) 根据 `is_linear` 自动选择**线性横排**或**分支/回退 DAG 分层布局**（平行边自动错位防重叠）；[RuleStateCompactBar.tsx](file:///Users/whyxian/Developer/cv-stream-base/frontend/src/components/workflow/RuleStateCompactBar.tsx) 同时聚合该画面自身的**单流状态机与参与的跨摄像头状态机（`1/N` 切换 + `跨路/MULTI` 角标）**，并基于 CSS 容器查询（`@container`）在窄格自动降级为点阵进度，点击展开 [RuleStateSvgGraph.tsx](file:///Users/whyxian/Developer/cv-stream-base/frontend/src/components/workflow/RuleStateSvgGraph.tsx) 交互式矢量图。
4. 跨摄像头联合状态机（`scope="multi"`）由 `RuleCoordinator` 统一调度与加锁；若规则返回的 `RuleStateSnapshot.owner_id` 为空，协调器会自动按 `rule_id` 与 `stream_ids` 规范填充，支持同一工位多机位或跨多工位多条规则并存运行（见 `demos/rules.py` 中的 `demo_station_dual_cam_fsm` 与 `demo_line_relay_fsm`）。
