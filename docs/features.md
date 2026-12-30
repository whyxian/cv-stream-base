# 功能全景清单（Features Overview）

本文档汇总 `cv-stream-base` 当前已落地的核心功能模块，便于新成员快速了解基座能力、方案评估及二次开发选型。项目的目标运行画像与明确不做的边界（Non-Goals）见 [项目定位与边界声明](./project-positioning.md)。

---

## 能力总览

| 模块 | 核心价值 | 关键入口 |
| :--- | :--- | :--- |
| **视频流管线** | 稳定 RTSP 拉流、图层化渲染、硬编自适应推流与低延迟 WebRTC | `backend/src/cv_stream_base/core/ingest/` · `core/publish/` · `core/pipeline/` |
| **推理服务池** | 物理算力隔离、零重启热切换、双模式契约与 HTTP 熔断背压 | `backend/src/cv_stream_base/inference/` |
| **规则引擎与语音** | 单流/跨摄像头规则、多工位/单工位多机位 FSM、合规统计与四级降级语音 | `backend/src/cv_stream_base/rules/` · `frontend/src/voice/` |
| **工位统计与班次** | 每工位自定义班次（含跨午夜）、班次冻结快照、右侧挤压下钻与 CSV 导出 | `backend/src/cv_stream_base/api/routes_stats.py` · `frontend/src/components/stats/` |
| **日志、API 与双语** | 真异步三层日志、统一响应信封、基础安全与中英 100% 同步 | `backend/src/cv_stream_base/core/logging/` · `api/` · `core/i18n/` |
| **Web / Electron 控制台** | 多宫格 FLIP 视频墙、三栏配置工作台、数据统计看板与轻量桌面客户端 | `frontend/src/` · `frontend/electron/` |
| **可删 Demo 与离线门禁** | 零侵入 `demos/` 插件包（4 路全场景 + 14 天历史播种）、Compose 与离线门禁 | `backend/src/cv_stream_base/demos/` · `docker-compose.yml` · `Makefile` |

---

## 1. 视频流采集、渲染与低延迟推流管线

- **RTSP 稳定拉流（`RtspStream`）**
  - 基于 PyAV 按目标 FPS 降帧解码，支持 `keep` / `stretch` / `letterbox` / `center_crop` 四种长宽比预处理。
  - 单槽丢旧保新背压机制与指数退避重连；C 层 `rw_timeout` / `timeout` 封顶 5 秒，并通过残留线程追踪（`_draining_threads`）在快速重启前等待旧连接释放，避免打满工业相机并发连接上限。
  - 源码：[rtsp_stream.py](../backend/src/cv_stream_base/core/ingest/rtsp_stream.py)
- **FFmpeg + MediaMTX 实时推流（`VideoPublisher`）**
  - 自动探测可用硬件编码器（NVENC / QSV / VideoToolbox）；`auto` 模式下硬编连续启动失败达阈值时自动回退 `libx264`。
  - 断流占位图保活；POSIX 管道写采用一维字节视图与非阻塞 `select` 超时 Watchdog（防止推流端卡顿时永久挂死）。
  - 支持运行期动态修改 FPS / 码率 / 编码器并自动热重建 FFmpeg 进程；缺失 `ffmpeg` 时显式置 `running=False` 并阻断无效入帧。
  - 对外统一提供 **WebRTC（WHEP ~300ms）**、HLS、RTSP 播放地址。
  - 源码：[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py)
- **图层化渲染与告警抓拍（`FrameRenderer` / `StreamPipeline`）**
  - 内置无状态可组合图层：`PolygonLayer`（支持归一化 `[0..1]` 与像素多边形电子围栏、半透明 ROI 填充、红/绿告警切色、中文标签）→ `BBoxLayer`（中英双语检测框与状态色）→ 自定义 `extra_layers` → `HudLayer`。
  - 执行顺序调整为**先渲染再派发告警**，支持可选告警抓拍存图（`storage.alert_snapshots_enabled` / 目录配额 `alert_snapshots_max_files`）并自动回填 SQLite `events.image_path`。
  - 源码：[renderer.py](../backend/src/cv_stream_base/core/pipeline/renderer.py) · [runner.py](../backend/src/cv_stream_base/core/pipeline/runner.py)
- **Mock RTSP 测试工具**
  - 支持将本地测试视频或合成动态画面循环推送为 RTSP 流，并内置断流注入参数用于稳定性演练。
  - 源码：`backend/src/cv_stream_base/mock_rtsp/`

---

## 2. 推理服务池与算法解耦扩展

- **三一等实体持久化**
  - 推理服务（`inference_services`）、摄像头（`streams`）、跨摄像头联动规则（`multi_stream_rules`）各自独立持久化于 SQLite（[database.py](../backend/src/cv_stream_base/core/storage/database.py)）。
- **物理算力严格隔离与零重启热切换**
  - 多套同类算法以独立 `service_id` 注册，不做跨 GPU 节点自动故障转移；摄像头通过 `ManagedInferenceProxy` 在下一帧自动切换至新客户端，无需重启拉流/推流管线。
  - 服务配置校验、`registry.configure()` 与 SQLite 落盘在统一 `_op_lock` 临界区内原子完成（异常自动回滚），消除与新建流之间的 TOCTOU 竞态。
  - 源码：[registry.py](../backend/src/cv_stream_base/inference/registry.py) · [manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py)
- **双模式推理与三层兼容契约**
  - 同时支持 `json`（结构化检测框、告警与 `extra` 透传）与 `image`（算法直出标注图 + 解析 `X-CV-Has-Defect` / `X-CV-Has-Alert` / `X-CV-Extra` / `X-CV-Alerts` 响应头元数据）。
  - 驱动 `output_mode` 与规则 `supported_modes` 在后端元信息、前端动态过滤提示、后端保存校验三层强制对齐。
- **生产级 HTTP 推理客户端防护**
  - 可配置连接池（`max_connections`）与并发信号量背压（`max_concurrency`）。
  - 线程安全 + 单探针半开熔断器：仅传输异常、超时、`5xx` 与 `429` 触发熔断，`4xx` 与 JSON/字段解析异常不连坐共享该服务的其他摄像头；`cv2.imencode` 异常亦受熔断探针保护避免半开死锁。
  - 响应体流式 10MB 上限 + `cv2.imdecode` 前图像头分辨率上限校验（防解压炸弹 OOM）；敏感请求头与 `endpoint` URL 凭据自动脱敏并支持保存时保留回填。
  - 源码：[http_client.py](../backend/src/cv_stream_base/inference/http_client.py)
- **驱动字典内聚（`DISPLAY_MAP`）**
  - 目标类别/状态的多语言标签与边框颜色集中定义在后端 `inference/` 驱动内，无需在前端重复维护字典。

---

## 3. 后处理规则引擎、状态机（FSM）与跨端语音

- **单流与跨摄像头联合规则**
  - 内置滑窗/连续帧防抖、冷却去重、顺序 SOP 状态机、质检分支/回退状态机与跨摄像头协同告警（`RuleCoordinator`）。
  - `ActionSequenceRule` 默认关闭自动演示步进定时器（`demo_step_interval_sec = 0.0`），避免无检出时虚假推进。
  - 源码：`backend/src/cv_stream_base/rules/`
- **实时状态机中心（`RuleStateHub`）**
  - 维护活跃单流与跨摄像头规则状态快照（`RuleCoordinator` 自动回填 `owner_id`）并经 SSE 实时下发（`fingerprint()` 递归 JSON 序列化支持嵌套参数去重）；前端自动区分线性 SOP 与带分支/回退的 DAG 流程图渲染。
  - 单画面底部 `RuleStateCompactBar` 支持将当前流自身的**单流状态机与参与的跨摄像头状态机统一 `1/N` 切换**（跨流条目带「`跨路` / `MULTI`」角标）；右侧 `RuleStateGraphPanel` 使用 `<SegmentedTabs />` 并显示数量角标，支持多条跨摄像头规则直接切换。
  - 源码：[state_machine.py](../backend/src/cv_stream_base/rules/state_machine.py) · [RuleStateCompactBar.tsx](../frontend/src/components/workflow/RuleStateCompactBar.tsx) · [RuleStateGraphPanel.tsx](../frontend/src/components/workflow/RuleStateGraphPanel.tsx)
- **工位合规统计与每工位班次管理**
  - 后处理规则通过在 `AlgoAlert` 上标记 `outcome: "compliant" | "non_compliant" | None` 决定是否入库统计；摄像头通过 `station_id`（缺省回退 `stream_id`）轻量绑定工位，支持多路机位自动聚合到同一工位。
  - 支持每工位独立配置班次（`shift_configs` 表与 `_default` 全天兜底），支持跨午夜班次（凌晨时段归属班次开始日 `biz_date`）；事件入库瞬间冻结班次快照，修改班次不回溯篡改历史报表。
  - 提供 `/api/stats/shifts`、`/api/stats/summary`（`available_shifts` 按 `station_id` 联动过滤，无专属则回退 `_default`）、`/api/stats/events`、`/api/stats/events/{id}/snapshot` 与 `/api/stats/export.csv`（UTF-8 BOM + 防公式注入）；前端「数据统计」工作台支持工位切换自动纠偏无效班次，并采用**右侧挤压式事件明细面板**（无暗色遮罩，带平滑滑入与列表淡入上浮切换动画）。
  - 源码：[shifts.py](../backend/src/cv_stream_base/core/storage/shifts.py) · [routes_stats.py](../backend/src/cv_stream_base/api/routes_stats.py) · [StatsWorkspace.tsx](../frontend/src/components/stats/StatsWorkspace.tsx)
- **四级降级跨端语音播报**
  - 语音事件由后端规则生成并经实时 SSE 下发（历史 `replay` 自动剥离，防止刷新页面重复播报）。
  - 前端按 `AudioUrl → Web Speech → Electron 原生 TTS（macOS say / Windows SAPI / Linux espeak-ng）→ Beep` 自动降级，支持全局/单流静音、播报范围（全部流 / 仅焦点）、音量与语速调节。
  - 源码：`frontend/src/voice/` · [语音播报指南](./voice-announcement.md)
- **无侵入二次开发入口**
  - `create_app()`（[main.py](../backend/src/cv_stream_base/main.py)）支持直接注入 `extra_inferences`、`extra_inference_specs`、`extra_single_rules`、`extra_multi_rules` 与 `extra_overlay_layers`，无需修改内置字典或 `core/` 内核。

---

## 4. 三层日志、API 契约与全栈国际化

- **真异步三层日志（`LogHub`）**
  - 拆分内存锁（`_lock`）与磁盘/DB 锁（`_io_lock`），后台落盘不阻塞拉流线程与 API 请求。
  - **L1 业务日志**：面向现场人员，支持 SSE 实时推送、规则元数据绑定（`rule_id` / `rule_name` / `rule_scope` / `related_stream_ids`）、联合规则 1 条 SSE 多画面投影、前端规则徽章与按规则筛选下拉框、SQLite 索引（含 `idx_biz_logs_ts` 独立倒序索引）与按天切分文本/JSONL（单日 200MB 封顶）。
  - **L2 开发日志**：按模块与级别轮转并 gzip 压缩。
  - **L3 AI 诊断快照**：故障上下文与面包屑落盘 `incidents/`（配额最多保留 500 份）。
  - 业务告警事件（`record_event()`）走独立高优先级 `_event_queue` 并在写循环优先排空，避免普通开发日志打满队列时静默丢弃告警。
  - 源码：[hub.py](../backend/src/cv_stream_base/core/logging/hub.py) · [三层日志规范](./three-tier-logging-spec.md)
- **统一 API 契约与基础安全**
  - 全站统一 `{code, message, data}` 响应信封、语义化 `ApiCode`（如 `OK`、`BAD_REQUEST`、`SERVICE_UNAVAILABLE`、`SSE_SUBSCRIBER_LIMIT`）与全局异常脱敏处理器（[responses.py](../backend/src/cv_stream_base/api/responses.py)）。
  - 轻量管理令牌（`CV_API_TOKEN`）保护、RTSP/HTTP URL SSRF 拦截（`probe_rtsp()` 强制校验协议与元数据地址）、导出与日志凭据脱敏。
  - `/api/health` 核心依赖异常时返回 `503`；`/api/metrics` 导出 Prometheus 文本与 JSON 指标。
- **全栈中英双语 100% 同步**
  - 前后端统一采用三段式 Key（`ui.*` / `api.*` / `log.*`），`zh-CN` 与 `en-US` 键集合及占位符由自动化单测强制校验一致，前端支持即时无刷新切换。

---

## 5. Web & Electron 暗色战术控制台

- **大屏监控与工位卡片双视图**
  - 多宫格视频墙支持 `单画面 / 4宫格 / 1+5焦点 / 9宫格` 布局切换，内置平滑 FLIP 缩放位移动画（无重连切换）与 1+5 点击换焦点；支持双击放大、本地截图、全屏、重连与重启管线。
  - 工位卡片模式支持各路画面与实时业务日志并排监控。
  - 源码：[StreamWall.tsx](../frontend/src/components/StreamWall.tsx) · [StreamPlayer.tsx](../frontend/src/components/StreamPlayer.tsx)
- **三栏配置工作台**
  - 可视化增删改查摄像头（含 RTSP 实时探测、配置导入/导出）、推理服务与跨流联合规则；基于后端 Pydantic JSON Schema 动态生成表单（含多边形等复杂 JSON 字段编辑器）。
  - 源码：[StreamConfigWorkspace.tsx](../frontend/src/components/StreamConfigWorkspace.tsx) · [DynamicParamsForm.tsx](../frontend/src/components/DynamicParamsForm.tsx)
- **统一微动效与断线自愈**
  - 全站统一滑动 `<SegmentedTabs />`（[SegmentedTabs.tsx](../frontend/src/components/SegmentedTabs.tsx)）与克制型入场动画（`plt-pop-in` / `plt-fade-up` / `plt-fade-in`，自动兼容 `prefers-reduced-motion`）。
  - SSE 业务日志流连续快速失败后自动转入 30 秒慢速保活重试，并在 [BizLogPanel.tsx](../frontend/src/components/BizLogPanel.tsx) 提供手动重连按钮。
- **Electron 轻量桌面端**
  - 提供跨平台原生 TTS、WHEP 信令代发桥接、单实例锁（`requestSingleInstanceLock` 二次启动聚焦已有窗口）、渲染进程崩溃限频自动重载（`render-process-gone`）以及最小权限白名单（仅放行 `fullscreen` / `clipboard-sanitized-write`）。
  - 源码：[main.cjs](../frontend/electron/main.cjs)

---

## 6. 一键部署、可删全场景 Demo 与纯本地离线门禁

- **独立可拔插 9 路全场景 Demo（`backend/src/cv_stream_base/demos/`）**
  - 通过 `CV_ENABLE_DEMOS` 开关与 `try/except ImportError` 软加载并经 `create_app()` 扩展接口无侵入注入；删掉整个 `demos/` 目录或设为 `false` 即可零残留移除。
  - **新能源动力电池包智能产线 · 9 路全域监控**（填满 9 宫格，覆盖 7 大工位）：`json` + `PolygonLayer` 围栏防抖、多帧轨迹越线（`pack_zone_crossing`）、`image` 焊缝标注图直出（`cell_laser_weld`）、线性 5 步 SOP 状态机、EOL 分支 DAG 状态机、**2.0 单流 3 帧异步 VLM 复核**、**2.0 双目同期帧联合异步 VLM 复核**、同工位双视角告警与 FSM 并存、5 路混合整线接力 FSM、无状态水印图层、外部 HTTP 参考服务与 7 工位 14 天历史统计数据自动播种。
  - 源码：[demos/README.md](../backend/src/cv_stream_base/demos/README.md)
- **Docker Compose 一键编排**
  - 集成 MediaMTX + FastAPI 后端 + Nginx 前端 + 可选 `--profile mock` Mock RTSP（默认 9 路合成流填满 9 宫格），所有容器内置 `json-file` 日志轮转（20MB × 5）与健康检查。
  - 源码：[docker-compose.yml](../docker-compose.yml)
- **纯本地离线质量门禁**
  - `make install-hooks`：启用 `.githooks/pre-commit`（按目录增量检查 + 大文件/私钥/明文 RTSP 凭据防误提交守卫）与 `.githooks/pre-push`（全栈 `make check`）。
  - `make check`：覆盖后端（`ruff` 含 `S` 安全/`C90` 复杂度/`PERF` + `pyright` 覆盖 `src`/`tests` + **152 项 `pytest`**）、前端（`biome` 覆盖 `src`/`electron` + `node --check` + `tsc` + **37 项 `vitest`** + `vite build`）与基础设施（`docker compose config` + Hook 语法校验）。
  - `make format`：一键全栈自动格式化。
