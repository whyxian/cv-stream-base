# 三层日志体系架构与跨项目迁移规范

> **文档定位**：本规范提炼自 `cv-stream-base`，定义了一套面向**“现场业务人员 + 研发运维人员 + AI 排障助手”**的三层日志标准架构。本规范与具体业务领域和编程语言解耦，可直接作为蓝本迁移至 Python、Go、TypeScript/Node.js、Java、Rust 等任意后端或桌面端项目。

---

## 一、设计背景与核心原则

传统项目通常只有一套日志，往往陷入两难：写得太简略，研发和 AI 排查不出根因；写得太详细，现场业务人员看不懂且刷屏，拿报错截图找 IT 时缺乏定位锚点。

本规范将日志按**目标读者**严格拆分为三层，同时在代码调用侧保持统一：

| 层级 | 目录 | 目标读者 | 核心诉求 | 格式载体 | 默认保留期 |
|---|---|---|---|---|---|
| **L1 业务层（Biz）** | `logs/biz/` | 现场业务/操作人员、一线客服 | 说人话、给安全感（运行心跳）、报错带明确故障码与应对建议、支持前端实时查看与本地复盘导出 | 可读纯文本 `.log` + 查询用 `.jsonl` + SSE 实时流 | **15 天** |
| **L2 开发层（Dev）** | `logs/dev/` | 研发、测试、运维工程师 | 目录清晰、时序连贯、支持按全局/异常/模块独立排查、支持 grep 与滚动压缩 | 标准结构化文本 `.log`（轮转 `.gz`） | **30 天** |
| **L3 AI 诊断层（AI）** | `logs/ai/` | AI 编程/排障助手（LLM Agent） | 高信噪比、机器可解析、自带源码行号、脱敏配置、实时指标快照与故障前状态面包屑，单文件即可定位根因 | `.jsonl`（NDJSON）+ `incidents/*.json` 独立故障包 | **7 天** |

### 四条架构铁律

1. **一次调用，自动分流（Write Once, Fan-out）**：业务代码中严禁在同一个位置手动写三遍日志；调用一次 `biz_error()` 自动同步分流至 L1 + L2 + L3。
2. **统一错误码贯穿三层（Unified Error Code）**：所有可预期的业务/基础设施异常必须定义标准错误码（如 `E-NET-001`）。现场人员报出一个错误码，研发或 AI 可在毫秒级精准关联到对应的 L2 堆栈与 L3 故障快照包。
3. **全异步零阻塞 I/O（Non-blocking Async Writer）**：主业务线程严禁直接执行磁盘写入、文件轮转或 `gzip` 压缩；所有层的磁盘 I/O 统一通过有界内存队列交由后台写线程处理，队列满时“丢日志保业务”。
4. **默认自动脱敏（Sanitization by Default）**：所有 URL 内嵌账密、Token、API Key、密码字段在进入日志队列或推送前端前，必须递归完成掩码脱敏，防止凭据泄露至前端或外部大模型。

---

## 二、整体流转拓扑与分流规则

```mermaid
flowchart LR
    subgraph Caller["业务模块代码 (ScopedLogger)"]
        B0["log.breadcrumb()"]
        D1["log.dev_debug / dev_info"]
        D2["log.dev_warning / dev_error"]
        L1["log.biz_info / biz_warning / biz_error"]
    end

    B0 -->|"写入内存环形队列"| Crumb["实体状态面包屑池\n(默认最近 20 条)"]
    D1 -->|"级别短路判断"| Q["有界异步队列\n(Queue)"]
    D2 --> Q
    L1 -->|"10s 同类去重"| SSE["SSE 实时推送 + 内存缓冲\n(最近 200 条)"]
    L1 --> Q

    Q --> W["后台单写线程\n(句柄缓存 + 异步轮转)"]

    W --> OutBiz["L1: logs/biz/YYYY-MM-DD.{log,jsonl}"]
    W --> OutDev["L2: logs/dev/{app,error,modules/*}.log"]
    W --> OutAI["L3: logs/ai/YYYY-MM-DD.jsonl"]
    Crumb -.->|"故障时自动附带"| OutAI
    W -->|"达标且未在30s冷却期"| OutInc["L3: logs/ai/incidents/*.json"]
```

### 调用方法与分流矩阵

| 调用方法 | L1 业务层（文件 + SSE） | L2 开发层（`app` / `error` / `modules`） | L3 AI 诊断层（`.jsonl`） | L3 Incident 独立快照包 |
|---|---|---|---|---|
| `breadcrumb(event, **detail)` | - | - | 仅存入内存面包屑缓冲，供后续异常附带 | - |
| `dev_debug` / `dev_info` | - | 写入 `app.log` + `modules/<mod>.log` | -（保持高信噪比，不记流水） | - |
| `dev_warning` | - | 写入 `app.log` + `modules/<mod>.log` | 写入 | 若配置阈值为 `WARNING` 则触发 |
| `dev_error` | - | 写入 `app.log` + `error.log` + `modules/<mod>.log` | 写入（含堆栈与源码坐标） | **触发**（受冷却限流保护） |
| `biz_info` | 写入 + SSE 推送 | 写入 `app.log` + `modules/<mod>.log` | 写入（附带 `biz_message`） | - |
| `biz_warning` | 写入（带去重）+ SSE 推送 | 写入 `app.log` + `modules/<mod>.log` | 写入 | 若配置阈值为 `WARNING` 则触发 |
| `biz_error` | 写入（带去重 + 错误码 + 建议）+ SSE 推送 | 写入 `app.log` + `error.log` + `modules/<mod>.log` | 写入（全量上下文 + 堆栈） | **触发**（受冷却限流保护） |

---

## 三、标准目录结构规范

所有项目统一在运行根目录下生成 `logs/`（并加入 `.gitignore`），严禁将日志散落在源码目录或临时目录：

```text
logs/
├── biz/                                            # 【第一层】现场业务日志（默认保留 15 天）
│   ├── 2026-12-01.log                              # 纯文本格式，方便现场人员记事本打开或直接发给 IT
│   └── 2026-12-01.jsonl                            # 结构化格式，供前端“历史复盘”按等级/实体/关键词检索
│
├── dev/                                            # 【第二层】开发运维日志（默认保留 30 天，超限轮转 + gzip）
│   ├── app.log                                     # 全局聚合总表（跨模块排查完整时间线必看）
│   ├── app.log.1.gz                                # 历史滚动压缩包
│   ├── error.log                                   # 全局异常专表（仅 ERROR/CRITICAL，线上出事第一眼看它）
│   └── modules/                                    # 按业务子模块物理分流（单模块深挖免受其它模块干扰）
│       ├── ingest.log
│       ├── worker.log
│       └── api_server.log
│
└── ai/                                             # 【第三层】AI 诊断日志（默认保留 7 天）
    ├── 2026-12-01.jsonl                            # 按天追加的结构化诊断事件流（NDJSON）
    └── incidents/                                  # 【核心】独立异常现场快照包（单文件几 KB，直接投喂 AI）
        └── 20261201_142003_12_E-NET-001_node01.json
```

> **开发层开关约定**：`app.log`、`error.log`、`modules/*.log` 三类输出必须支持通过配置文件独立开关，且**默认全部开启**。

---

## 四、各层详细格式与契约规范

### 4.1 第一层：现场业务日志（L1 Biz）

#### （1）文本落盘格式（`logs/biz/YYYY-MM-DD.log`）
面向不懂代码的现场人员，禁用英文堆栈与晦涩术语，采用固定中文模板：

```text
[2026-12-01T14:20:03.412+08:00] [异常] [1号工位] 摄像头画面接收超时，2.0秒后进行第2次重连（错误码：E-RTSP-002） | 排查建议：摄像头可能出现网络抖动或死机，系统将自动尝试重连
[2026-12-01T14:20:30.005+08:00] [正常] [1号工位] 运行正常（近 30 秒处理 360 帧，平均耗时 18ms）
```

#### （2）结构化落盘与 SSE 推送 Schema（`BizLogEntry`）

```json
{
  "id": "9f82c1a04b12",
  "ts": "2026-12-01T14:20:03.412+08:00",
  "level": "ERROR",
  "entity_id": "cam_01",
  "entity_name": "1号工位",
  "message": "摄像头画面接收超时，2.0秒后进行第2次重连",
  "error_code": "E-RTSP-002",
  "hint": "摄像头可能出现网络抖动或死机，系统将自动尝试重连",
  "repeat_count": 1,
  "rule_id": "station_a_dual_fsm",
  "rule_name": "A工位-双视角流程状态机",
  "rule_scope": "multi",
  "related_stream_ids": ["cam_01", "cam_02"]
}
```
> 注：在视频项目中 `entity_id` 可具象命名为 `stream_id`；在物联网项目中可命名为 `device_id`；在多租户/任务系统中可命名为 `task_id` 或 `channel_id`。`rule_id` / `rule_name` / `rule_scope`（`"single" | "multi"`）/ `related_stream_ids` 为可选规则归属字段：跨摄像头联合规则只发送 **1 条** SSE 与统计事件，但前端与后端按 `stream_id == target || target in related_stream_ids` 过滤，确保参与该联合规则的任意摄像头日志区域都能看到。

#### （3）L1 必备的三大体验机制
1. **防刷屏去重折叠（Deduplication）**：同一 `(entity_id, error_code, message)` 在去重窗口（默认 `10s`）内重复触发时，抑制推送与写盘并累加计数；窗口结束后下一次输出时附带 `repeat_count`（如 `×12`）。
2. **静默期运行心跳（Heartbeat）**：高频运行系统正常态不应逐次打日志，而应每隔固定周期（默认 `30s`）输出一条汇总正常日志，让现场人员确认系统“活着且在干活”。
3. **内存环形缓冲 + SSE 重连回放（RingBuffer Replay）**：服务端在内存维护最近 `N` 条（默认 `200` 条）业务日志；前端建立或刷新 SSE 连接时，立即补发缓冲记录，确保刷新页面不白屏。

#### （4）标准前端对接 HTTP/SSE 接口契约
- `GET /api/logs/biz/stream?replay=150`：SSE 实时流（事件名 `biz_log`，空闲每 15 秒发送 `: keepalive\n\n` 保活）。**前端架构要求**：无论页面上有几个日志框组件，全局只建立 **1 条** SSE 连接写入前端 Store，再由各组件按 `entity_id` 过滤展示。
- `GET /api/logs/biz/dates`：返回本地现存可回溯的日期列表（近 15 天，倒序）。
- `GET /api/logs/biz/history?date=YYYY-MM-DD&level=&keyword=`：检索指定日期历史记录。
- `GET /api/logs/biz/download?date=YYYY-MM-DD`：下载纯文本 `.log` 原文件供现场发送给 IT。

---

### 4.2 第二层：开发者日志（L2 Dev）

#### （1）行格式标准
```text
2026-12-01 14:20:03.412 | ERROR   | app.dev.rtsp_ingest | [entity=cam_01 frame=108 trace=7a3f91c2b0 code=E-RTSP-002] Read timeout on rtsp://admin:***@10.0.0.1/live | {"attempt": 2, "delay_sec": 2.0}
TimeoutError: read timed out
  File "...", line 236, in _run_loop
    ...
```

格式要素：`毫秒级本地时间 | 左对齐等级 | 模块层级名 | [关联ID标签] 主消息 | 脱敏JSON上下文`（若有异常则换行附完整 Traceback）。

#### （2）轮转与清理规范
- 单文件达到上限（默认 `50MB`）自动滚动，后台异步压缩为 `.1.gz`；
- 每日自动扫描清理超过 `retention_days`（默认 `30` 天）的历史归档，但**永不误删当前无后缀的活跃日志文件**（`app.log`、`error.log`、`modules/*.log`）。

---

### 4.3 第三层：AI 诊断日志（L3 AI）

把普通文本日志直接喂给大模型排查问题之所以效率低，是因为缺少**精确源码位置、事发时的系统状态指标、以及报错前最后几步发生了什么**。因此 L3 必须在触发时自动组装 **6 大要素**：

#### 标准 Schema（`AiLogEvent`）

```json
{
  "event_id": "f0ea0d74836b451e",
  "ts": "2026-12-01T14:20:03.412+08:00",
  "level": "ERROR",
  "module": "rtsp_ingest",
  "entity_id": "cam_01",
  "seq_id": 108,
  "trace_id": "7a3f91c2b0",
  "error_code": "E-RTSP-002",
  "message": "RTSP stream error (TimeoutError), retrying in 2.0s",
  "biz_message": "1号工位摄像头连接中断，2.0秒后进行第2次重连",
  "source": {
    "file": "src/core/ingest/rtsp_stream.py",
    "function": "_run_loop",
    "line": 358
  },
  "context": {
    "attempt": 2,
    "rtsp_url": "rtsp://admin:***@192.168.1.10:554/stream1",
    "transport": "tcp"
  },
  "metrics_snapshot": {
    "state": "RECONNECTING",
    "src_fps": 0.0,
    "out_fps": 0.0,
    "reconnect_count": 2,
    "avg_algo_ms": 18.4
  },
  "recent_breadcrumbs": [
    {
      "ts": "2026-12-01T14:19:50.100+08:00",
      "module": "rtsp_ingest",
      "event": "connected",
      "detail": {"attempt": 0}
    },
    {
      "ts": "2026-12-01T14:20:03.410+08:00",
      "module": "rtsp_ingest",
      "event": "reconnect_scheduled",
      "detail": {"attempt": 2, "delay_sec": 2.0, "error_code": "E-RTSP-002"}
    }
  ],
  "exception": {
    "type": "TimeoutError",
    "message": "Stream read timed out after 5.0s",
    "traceback": "Traceback (most recent call last):\n  ..."
  }
}
```

#### Incident 独立快照包与冷却限流规范
- **触发条件**：当事件等级 `>= incident_min_level`（默认 `ERROR`）时，除追加写入按天的 `YYYY-MM-DD.jsonl` 外，额外在 `logs/ai/incidents/` 下生成一份格式化缩进的独立 `.json` 文件，文件命名格式为：
  `<YYYYMMDD_HHMMSS_us>_<error_code>_<entity_id>.json`
- **排障工作流**：发生线上故障时，无需翻找几百 MB 的日志文件，直接按错误码找到这一个几 KB 的 `.json` 丢给 AI 即可一次定位。
- **冷却限流（Cooldown）**：必须按 `(entity_id, error_code)` 维护冷却计时（默认 `incident_cooldown_sec = 30s`）。冷却期内同一实体的同类错误只追加轻量 `.jsonl` 行，不再重复生成独立 `incidents/*.json` 小文件，防止下游宕机引发异常风暴耗尽磁盘 IOPS 与 inode。

---

## 五、错误码字典与安全脱敏规范

### 5.1 错误码集中注册规范
项目中必须建立唯一集中的错误码枚举与字典表（禁止在业务代码里手写魔法字符串）：
- **编码格式**：`E-<模块/领域缩写>-<三位数字>`，如 `E-DB-001`、`E-HTTP-002`、`E-AUTH-001`。
- **绑定元数据**：每个错误码绑定 `summary_zh`（中文简述）与 `it_hint_zh`（给现场人员和一线运维的默认排查提示）；调用 `biz_error(..., code=ErrorCode.XXX)` 未显式传 `hint` 时自动补全默认提示。

### 5.2 自动脱敏规则
日志脱敏器必须是纯函数且递归处理任意嵌套 `dict / list / tuple / str`：
1. **URL 内嵌凭据正则掩码**：匹配 `scheme://user:password@host` 并替换为 `scheme://user:***@host`。
2. **敏感键名黑名单**：凡键名（忽略大小写）命中 `password`、`passwd`、`pwd`、`secret`、`token`、`api_key`、`apikey`、`authorization`、`access_token` 等，其值一律替换为 `"***"`。

---

## 六、高性能实现工程规范（防卡顿必做项）

在新项目中实现 `LogHub` 时，必须满足以下 5 项性能指标：

1. **单后台写线程 + 有界队列**：使用容量固定的线程安全队列（如 `maxsize=4096`）统一承接 L1/L2/L3 落盘任务；队列满时使用非阻塞 `put_nowait` 直接丢弃，**绝不阻塞主业务线程**。
2. **低级别快速短路**：在 `emit_dev` 入口处第一时间判断 `level >= dev_min_level` 与是否需要写 AI 层；若均不满足（例如生产环境 `INFO` 下调用 `dev_debug`），立即 `return`，跳过调用栈采集、正则脱敏和 JSON 序列化。
3. **按天文件句柄缓存复用**：后台写线程对当天的 `biz/*.log`、`biz/*.jsonl`、`ai/*.jsonl` 采用行缓冲模式（如 `buffering=1`）保持句柄常驻复用，避免高并发下每条日志重复 `open/close` 系统调用；跨天（日期变更）时自动刷盘关闭旧句柄并触发过期文件清理。
4. **指标采集回调惰性求值**：各业务模块通过 `register_entity(id, metrics_provider=fn)` 注册指标函数，**仅在真正需要生成 L3 AI 日志时**才调用该函数获取快照，平时零开销。
5. **同步屏障 `flush()` 与优雅退出 `close()`**：提供基于事件屏障（Barrier Event）的 `flush(timeout)` 方法，确保测试断言与服务停机前所有队列中的三层日志完整落盘并安全关闭全部句柄。

---

## 七、标准配置模板与代码接口契约

### 7.1 通用 YAML 配置模板

```yaml
logging:
  root_dir: "logs"

  # 第一层：现场业务日志
  biz:
    enabled: true
    retention_days: 15
    heartbeat_interval_sec: 30.0
    dedup_window_sec: 10.0
    memory_buffer_size: 200
    write_jsonl: true

  # 第二层：开发者日志（三类文件均可独立开关，默认全开）
  dev:
    enabled: true
    level: "INFO"               # DEBUG | INFO | WARNING | ERROR
    retention_days: 30
    max_file_mb: 50
    compress_rotated: true
    enable_app_log: true
    enable_error_log: true
    enable_module_logs: true
    console_enabled: true

  # 第三层：AI 诊断日志
  ai:
    enabled: true
    retention_days: 7
    breadcrumb_limit: 20
    enable_incidents: true
    incident_min_level: "ERROR" # WARNING | ERROR | CRITICAL
    incident_cooldown_sec: 30.0
```

### 7.2 业务侧最小调用接口契约（`ScopedLogger`）

无论底层用什么语言实现，暴露给业务开发者的接口应保持如下简洁形态：

```python
# 1. 获取绑定了模块名与业务实体 ID 的记录器
log = log_hub.get_logger(module="order_sync", entity_id="shop_01")

# 2. 记录关键状态跃迁面包屑（纯内存操作，异常时自动附带进 AI 快照）
log.breadcrumb("sync_started", cursor="2026-12-01T00:00:00Z")

# 3. 常规开发调试日志（仅进入 L2 Dev）
log.dev_info("Fetched batch from remote API", count=120, cost_ms=45)

# 4. 业务通知/告警/异常（一次调用，自动完成 L1 + L2 + L3 三层分流与脱敏）
log.biz_error(
    "门店订单同步失败，系统将在 10 秒后自动重试",
    code=ErrorCode.API_TIMEOUT,
    dev_msg="Remote ERP endpoint timed out after 5.0s",
    context={"endpoint": "https://user:secret@erp.example.com/orders", "retry": 1},
    exc=err,
)
```

---

## 八、跨项目迁移指南与 AI 一键生成提示词

### 8.1 跨领域实体字段映射建议

将本规范迁移到其他类型项目时，只需将“实体标识”替换为对应业务的主维度即可：

| 项目类型 | `entity_id` 对应概念 | `seq_id` 对应概念 | `metrics_snapshot` 建议采集指标 |
|---|---|---|---|
| **工业视觉 / 音视频**（本项目） | `stream_id`（摄像头 ID） | `frame_id`（帧号） | 输入/输出 FPS、丢帧数、重连次数、算法耗时 |
| **Web 后端 / SaaS 服务** | `tenant_id` 或 `service_name` | `request_id` | 当前并发请求数、DB 连接池使用率、接口 P95 延迟 |
| **物联网 / 硬件上位机** | `device_id` / `plc_id` | `packet_seq` | 串口/TCP 连接状态、信号强度、指令队列深度 |
| **数据处理 / 定时任务管线** | `job_id` / `dag_id` | `batch_id` | 已处理行数、失败行数、内存占用、吞吐速率 |

### 8.2 迁移验收 Checklist

在新项目中落地完成后，按以下 10 条逐项核对：
- [ ] `logs/biz`、`logs/dev`（含 `app`/`error`/`modules`）、`logs/ai`（含 `incidents`）目录自动按需创建并已加入 `.gitignore`
- [ ] 调用一次 `biz_error` 能同时在 L1、L2、L3 看到对应记录，且 `error_code` 完全一致
- [ ] URL 中的账号密码与敏感字段（`password`/`token`/`api_key`）在三层产物中均已被替换为 `***`
- [ ] L1 同类错误在 `dedup_window_sec` 内不会重复刷屏
- [ ] L2 在 `INFO` 级别下调用 `dev_debug` 能够快速短路，且所有文件写入与 gzip 压缩均在后台线程异步执行
- [ ] L3 异常事件包含准确的调用方源码 `file`、`function`、`line`、`metrics_snapshot` 与 `recent_breadcrumbs`
- [ ] L3 `incidents/*.json` 具备冷却限流保护，连续报错风暴下不会生成海量小文件
- [ ] 当天日志文件句柄在后台线程中复用，跨天自动切换并清理超出保留期（15/30/7 天）的旧文件
- [ ] `flush()` 与 `close()` 在服务退出时能确保队列残余日志全部落盘
- [ ] （若有前端日志框）SSE 接口支持建连补发内存环形缓冲，且前端全局复用单条 SSE 连接

### 8.3 附：迁移至新项目时的 AI 提示词模板

日后开启任何新项目时，只需将本文档复制到新仓库的 `docs/three-tier-logging-spec.md`，然后向 AI 助手发送以下指令即可快速生成适配该语言栈的完整实现：

```text
请仔细阅读 docs/three-tier-logging-spec.md 中的《三层日志体系架构与跨项目迁移规范》，
结合当前项目的技术栈（语言/框架），在项目中完整实现该三层日志模块（包含统一错误码字典、
递归敏感信息脱敏、单后台线程异步落盘与句柄缓存、L1 业务日志去重与 SSE/历史导出接口、
L2 可配置总表/异常表/模块分表滚动压缩、L3 AI 诊断 JSONL + 带冷却限流的 Incident 快照包
+ 状态面包屑），并按照文档末尾的「迁移验收 Checklist」编写完整的单元测试并运行通过。
当前项目的核心实体标识字段命名为：<在此填入如 device_id / task_id / tenant_id>。
```
