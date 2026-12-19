# CV Stream Base 项目全面体检与缺陷清单

> **审计日期**：2026-12-18  
> **总评**：这是一个「穿了 Palantir Gotham 战袍、写了 2,700 行工程规范、但内核仍停留在单机演示级」的工业视觉基座。代码整洁度、中英双语与本地门禁形式感很强，但一旦拉去工厂 7×24 小时跑 8~16 路真摄像头，以下问题会按优先级依次将其击穿。

## 优先级定义

| 等级 | 含义 | 处置标准 |
| :--- | :--- | :--- |
| **P0** | 阻断 / 致命 | 上线即翻车、核心业务契约断裂、严重安全漏洞、7×24 必满盘或全站假死类问题，必须立刻修复 |
| **P1** | 高危 / 核心短板 | 多路扩展性瓶颈、资源/线程泄漏、竞态/状态丢失、工业核心能力缺失、桌面端与 WebRTC 关键缺陷 |
| **P2** | 中危 / 工程债 | 性能优化、API/OpenAPI 规范化、代码可维护性重构、镜像瘦身与文档同步 |

## 缺陷总览统计

| 分类 | P0 | P1 | P2 | 小计 |
| :--- | :---: | :---: | :---: | :---: |
| 一、致命级硬伤（安全、核心契约与阻塞死锁） | 7 | 1 | 1 | 9 |
| 二、视频管线、推理与多路扩展性瓶颈 | 0 | 6 | 1 | 7 |
| 三、存储、日志与 7×24 磁盘耗尽隐患 | 1 | 3 | 2 | 6 |
| 四、工业场景核心能力、规则引擎与 API/SSE 缺陷 | 1 | 5 | 1 | 7 |
| 五、前端、WebRTC 与 Electron 桌面端短板 | 0 | 5 | 1 | 6 |
| 六、基础设施、CI/CD、测试与文档治理倒挂 | 0 | 3 | 1 | 4 |
| **合计** | **9** | **23** | **7** | **39** |

---

## 一、致命级硬伤（安全、核心契约与阻塞死锁）

- [x] **[P0] 1.1 `LogHub._lock` 持锁执行磁盘 I/O、50MB Gzip 压缩与 SQLite Commit（假异步日志）** *(已修复：拆出 `_io_lock`，`_dispatch_write` 落盘与 DB 写入彻底移出 `_lock`)*
  - **位置**：[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L137-L168)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L649-L658)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L700-L748)
  - **问题描述**：后台写线程 `_dispatch_write()` 全程持有 `self._lock` 执行同步文件写入（`.log` / `.jsonl`）、SQLite `INSERT + commit()`（`busy_timeout` 最长 5 秒）、incident JSON 落盘以及 `_CompressingRotatingFileHandler.doRollover()` 的 50MB 同步 gzip 压缩。与此同时，所有 RTSP 拉流线程、Pipeline 线程与 FastAPI 请求在调用 `emit_biz()`、`add_breadcrumb()`、`get_recent_biz_logs()`、`subscribe_biz_logs()` 时都要抢同一把 `self._lock`。
  - **生产影响**：日志滚动压缩（1~4 秒 CPU 阻塞）或工控机 eMMC/SD 卡写入抖动时，全站视频流管线与所有 API 请求一起假死。
  - **修复建议**：将队列消费与磁盘/SQLite/压缩操作彻底移出 `self._lock`（仅在操作内存环缓冲与 SSE 订阅列表时短持锁），并将 gzip 压缩异步化或交由外部 logrotate。

- [x] **[P0] 1.2 `http_image` 与规则引擎契约断裂（生产环境无法报警）** *(已修复：`HttpInferenceClient` 解析 `X-CV-Has-Defect`、`X-CV-Has-Alert`、`X-CV-Extra`、`X-CV-Alerts` 响应头)*
  - **位置**：[http_client.py](../backend/src/cv_stream_base/inference/http_client.py#L127-L132)、[builtin_single.py](../backend/src/cv_stream_base/rules/builtin_single.py#L137-L166)、[builtin_multi.py](../backend/src/cv_stream_base/rules/builtin_multi.py#L33-L37)
  - **问题描述**：在 `response_mode="image"` 下，`HttpInferenceClient.process()` 返回的 `AlgoResult` 中 `extra={}`、`alerts=[]`，完全未解析 HTTP 响应头或 multipart 元数据；但内置 `DefectFlagRule`（声明 `supported_modes=("image",)`）依赖 `extra["has_defect"]`，`MultiCamCoAlertRule` 依赖 `extra["has_alert"]`/`extra["has_defect"]`。
  - **生产影响**：`mock_image` 演示正常，但接入真实 `http_image` 算法服务后，生产环境永远无法触发缺陷或跨路协同告警。
  - **修复建议**：定义标准的 `http_image` 元数据响应协议（如 `X-CV-Has-Defect` / `X-CV-Alerts` 响应头或 `multipart/mixed` JSON+Image 响应体）并在 `HttpInferenceClient` 中解析填充 `extra` 与 `alerts`。

- [x] **[P0] 1.3 `HttpInferenceClient` 半开熔断器永久死锁 Bug** *(已修复：`cv2.imencode` 纳入 `try ... except` 熔断保护区间)*
  - **位置**：[http_client.py](../backend/src/cv_stream_base/inference/http_client.py#L57-L98)
  - **问题描述**：`_check_circuit_breaker()` 在第 65 行设置 `self._cb_half_open_probing = True`，但紧接着第 87~93 行的 `cv2.imencode()` 写在 `try ... except Exception: self._record_failure()` 代码块之外。若半开探测期间图像编码失败或抛异常，`_record_failure()` 不会被执行，`_cb_half_open_probing` 永远保持 `True`。
  - **生产影响**：共享该推理服务的所有摄像头会永久卡死在「half-open probe in progress」报错中，直到人工重载服务。
  - **修复建议**：将 `_cb_half_open_probing` 的状态复位包裹在 `try ... finally` 中，或把 `cv2.imencode()` 移入受熔断器异常捕获保护的区间内。

- [x] **[P0] 1.4 内置「生产规则」默认开启假 Demo 定时器** *(已修复：`ActionSequenceParams.demo_step_interval_sec` 默认值改为 `0.0`)*
  - **位置**：[builtin_single.py](../backend/src/cv_stream_base/rules/builtin_single.py#L260-L262)、[builtin_single.py](../backend/src/cv_stream_base/rules/builtin_single.py#L300)、[builtin_single.py](../backend/src/cv_stream_base/rules/builtin_single.py#L377-L426)
  - **问题描述**：`ActionSequenceRule` 的 `demo_step_interval_sec` 默认值为 `3.0`，即使算法一帧未检出，定时器也会自动推进 SOP 步骤 A→E；`QcBranchFlowRule` 更是 100% 定时器驱动的假剧本回放（`_QC_DEMO_SCENARIOS`），完全不读取 `snapshot.result`，却作为常规规则注册在 `BUILTIN_SINGLE_RULE_SPECS` 中。
  - **生产影响**：现场操作员选用内置 FSM 规则后，系统在无实际视觉检出的情况下持续产生虚假工步推进与虚假废品告警。
  - **修复建议**：将 `demo_step_interval_sec` 默认值改为 `0.0`（显式关闭），并将纯演示规则（如 `QcBranchFlowRule`）移出默认生产规则列表或加上明确的 `demo_only` 隔离开关。

- [ ] **[P0] 1.5 默认 `0.0.0.0` 监听 + 空 `api_token` 全裸奔 + 通配 CORS + 无 RBAC** *(部分裁剪：RBAC 多角色权限系统标记 **Won't Fix**，基座仅保留 `CV_API_TOKEN` 与 CORS 收紧)*
  - **位置**：[config.py](../backend/src/cv_stream_base/config.py#L182-L186)、[deps.py](../backend/src/cv_stream_base/api/deps.py#L23-L44)、[main.py](../backend/src/cv_stream_base/main.py#L135-L141)、[docker-compose.yml](../docker-compose.yml#L40-L51)
  - **问题描述**：`ServerConfig.host` 默认 `0.0.0.0`，`api_token` 默认 `""` 且 `_check_api_token` 在空 token 时直接放行所有管理/导出接口；`cors_origins` 默认 `["*"]` 且不支持环境变量覆盖；全系统只有单一静态共享密钥，没有用户角色（Viewer/Operator/Admin）和操作审计归属。
  - **生产影响**：默认部署暴露在工厂局域网内即可被任意主机未授权增删摄像头、篡改推理地址、导出明文 RTSP 密码，或被同网段恶意网页通过 CORS 静默劫持。
  - **修复建议**：非显式开发模式下禁止空 `api_token` 绑定 `0.0.0.0`；增加 `CV_CORS_ORIGINS` 环境变量覆盖并收紧默认 CORS；引入基础 RBAC 与审计操作人记录。

- [ ] **[P0] 1.6 MediaMTX 零鉴权 + 通配跨域 + 端口直绑 `0.0.0.0`** *(部分裁剪：MediaMTX 多角色内部鉴权标记 **Won't Fix**，内网部署按需收口端口与 `webrtcAllowOrigins`)*
  - **位置**：[mediamtx.yml](../infra/mediamtx/mediamtx.yml#L21-L51)、[docker-compose.yml](../docker-compose.yml#L11-L16)
  - **问题描述**：`mediamtx.yml` 注释掉了 `authMethod: internal` 与 `authInternalUsers`，`paths.all_others.source: publisher` 允许任意主机向任意路径推流或拉流；`webrtcAllowOrigins` 与 `hlsAllowOrigins` 均为 `['*']`；`8554`/`8888`/`8889`/`8189` 全部直接暴露在 `0.0.0.0`。
  - **生产影响**：局域网任意机器可往已配置路径推入伪造视频画面顶替真实摄像头，或从任意第三方网页跨域盗拉厂区实时视频流。
  - **修复建议**：启用 MediaMTX 内部鉴权（区分推流端、后端与只读播放端凭据），限制 `webrtcAllowOrigins` 为具体前端域名，并将内部推流端口仅绑定到 Docker 内网或 `127.0.0.1`。

- [x] **[P0] 1.7 两处 SSRF 绕过：`probe_rtsp()` 绕过校验与 `_reject_link_local_host()` 缺少 DNS 解析** *(已修复：`probe_rtsp()` 已强制前置 `validate_rtsp_url()`)*
  - **位置**：[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L405-L453)、[config.py](../backend/src/cv_stream_base/config.py#L107-L130)
  - **问题描述**：1）`PipelineManager.probe_rtsp()` 直接把未经过 `validate_rtsp_url()` 的 `resolved_url` 喂给 `av.open()`，允许探测 `file://`、`http://`、`concat:` 等任意 FFmpeg 协议；2）`_reject_link_local_host()` 仅校验字面量 IP，遇到域名（包括解析到 `169.254.169.254` 的 DNS 记录或 DNS Rebinding）时直接放行，且未拦截 `100.100.100.200` 等云元数据 IP 与非白名单内网端口。
  - **生产影响**：攻击者可通过 `/api/streams/probe` 或推理服务配置探测读取宿主机本地文件、云元数据或扫描内网敏感服务。
  - **修复建议**：`probe_rtsp()` 强制前置 `validate_rtsp_url()` 并严格限制协议仅限 `rtsp`/`rtsps`；在建立连接前解析 DNS 并校验所有返回 IP（禁止 link-local、回环及元数据地址）。

- [ ] **[P1] 1.8 凭据明文泄露链路（SQLite、导出接口、服务脱敏遗漏、前端存储与 SSE URL）** *(部分修复：`_mask_service_dump()` 已补全 `endpoint` URL 凭据脱敏与回填；内网场景下 SQLite 加密 / SSE Ticket / `safeStorage` 暂缓)*
  - **位置**：[database.py](../backend/src/cv_stream_base/core/storage/database.py#L159)、[routes_streams.py](../backend/src/cv_stream_base/api/routes_streams.py#L183-L200)、[registry.py](../backend/src/cv_stream_base/inference/registry.py#L85-L94)、[useStreamStore.ts](../frontend/src/stores/useStreamStore.ts#L12)、[api.ts](../frontend/src/sdk/api.ts#L343-L348)
  - **问题描述**：RTSP 密码和推理服务密钥明文存储在 SQLite；`GET /api/streams/export?sanitize_password=false` 允许导出明文密码；`_mask_service_dump()` 只脱敏 `headers`，未脱敏 `endpoint` URL 中内嵌的 `user:pass@` 与 `?api_key=`；前端将 `apiToken` 明文存于 `localStorage`，并通过 `?token=` 明文拼在 SSE URL 上。
  - **生产影响**：数据库备份、`/api/streams/services` 元信息响应及 Nginx/Uvicorn 访问日志均会持续泄露核心凭据。
  - **修复建议**：对静态敏感字段加密存储；`export` 接口移除明文导出或仅限高权限签名确认；`_mask_service_dump()` 同步脱敏 URL 凭据；SSE 改用短生命周期一次性 ticket 换取连接；Electron 端改用 `safeStorage` 存 Token。

- [ ] **[P2] 1.9 缺少 API 限流与输入边界校验** *(延后：内网管理面暂不引入全局 Rate Limit)*
  - **位置**：[routes_streams.py](../backend/src/cv_stream_base/api/routes_streams.py#L27)、[http_client.py](../backend/src/cv_stream_base/inference/http_client.py#L102)、[config.py](../backend/src/cv_stream_base/config.py#L14-L47)
  - **问题描述**：登录验证、历史日志全量扫描与批量导入接口均无限流；`_probe_semaphore = BoundedSemaphore(8)` 为全局配额，单客户端发 8 个慢探测即可占满；配置名称、查询参数与 `HttpInferenceParams.headers` 缺少长度/数量上限，且未禁止自定义 header 覆盖 `Host`/`Content-Type`。
  - **生产影响**：易受暴力破解、慢请求连接池耗尽与出站 HTTP 请求头污染/走私攻击。
  - **修复建议**：为关键接口增加速率限制；为字符串、字典与日志查询参数补充 `max_length`/`max_items` 约束，并过滤推理请求中的危险保留 Header。

---

## 二、视频管线、推理与多路扩展性瓶颈

- [x] **[P1] 2.1 `RtspStream.stop()` 无法打断 C 层阻塞导致僵尸线程与相机连接泄漏** *(已修复：C 层 `rw_timeout`/`timeout` 封顶 5s，`stop()` 超时残留线程由 `_draining_threads` 追踪并在 `start()` 前等待释放)*
  - **位置**：[rtsp_stream.py](../backend/src/cv_stream_base/core/ingest/rtsp_stream.py#L133-L143)、[rtsp_stream.py](../backend/src/cv_stream_base/core/ingest/rtsp_stream.py#L282)、[rtsp_stream.py](../backend/src/cv_stream_base/core/ingest/rtsp_stream.py#L310)
  - **问题描述**：`stop(timeout=5.0)` 仅设置 `_stop_event`，无法中断 C 层阻塞在 `av.open()` 或 `container.demux()`（`read_timeout_sec` 最高 120s）的拉流线程；超时后直接置 `self._thread = None` 丢弃句柄。
  - **生产影响**：重启流或修改配置后会并发拉起新连接，而旧连接仍在后台挂着，极易打爆工业相机 2~4 路并发 RTSP 会话上限并泄漏内存与 FD。
  - **修复建议**：为 PyAV 注册 `io_interrupt` / `timeout` 回调（轮询 `_stop_event`），或使用独立子进程/进程池隔离拉流以便强杀回收资源。

- [x] **[P1] 2.2 `VideoPublisher` 管道写无 Watchdog 挂死 & 硬件编码器超限死循环** *(已修复：POSIX `_write_all` 非阻塞 `select` 超时强杀重建；`auto` 硬编连续启动失败达阈值自动回退 `libx264`)*
  - **位置**：[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py#L58-L127)、[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py#L466)
  - **问题描述**：1）`_write_all(stdin, payload)` 向阻塞管道写入原始 BGR24 帧，若 MediaMTX 卡顿或 TCP 半开导致 FFmpeg 停止消费 stdin，写线程会永久阻塞在内核 `write()`；2）`detect_best_h264_encoder()` 全局缓存单个硬编器（如 `h264_nvenc`），超过消费级 NVIDIA GPU 的 3~8 路会话限制后只会无限崩溃重启，不会自动回退 `libx264`。
  - **生产影响**：推流管线呈现 `running=True` 但画面永久冻结；多路环境下部分摄像头永远起不来。
  - **修复建议**：为管道写入增加非阻塞/超时 watchdog（超时强杀重建 FFmpeg 进程）；硬编启动连续失败后自动按单路或全局维度降级到 `libx264`。

- [x] **[P1] 2.3 `VideoPublisher` 子进程竞态、运行时参数 Setter 无效及缺失 `ffmpeg` 误报运行中** *(已修复：`_stderr_thread` 纳入 `_proc_lock`，`_push_loop` 检测 `_config_version` 变更热重建，缺失 `ffmpeg` 时置 `running=False` 并阻断 `push()`)*
  - **位置**：[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py#L189-L278)、[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py#L340-L357)、[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py#L438-L448)
  - **问题描述**：`_spawn_process()` 修改 `self._stderr_thread` 未加 `_proc_lock`；`_push_loop()` 在循环外仅读取一次 `frame_interval = 1.0 / self._fps`，导致运行时调用 `set_fps()`/`set_bitrate()`/`set_encoder()` 静默无效；当系统缺少 `ffmpeg` 时 `start()` 仅打日志并返回 `self`，上层仍标记 `running=True`。
  - **生产影响**：动态调参失效、进程退出偶发异常、依赖缺失时状态误导运维。
  - **修复建议**：统一在 `_proc_lock` 下管理进程与 stderr 线程；在 `_push_loop()` 内响应参数变更并触发重建；缺失 `ffmpeg` 时明确置为错误态或抛异常。

- [ ] **[P1] 2.4 全局 `PipelineManager._op_lock` 串行阻塞所有生命周期操作**
  - **位置**：[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L79)、[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L116-L140)、[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L287-L326)
  - **问题描述**：`_op_lock` 在执行 `pipeline.stop()`（单路最长 15s）期间全程持有，且 `stop_all()` 串行停止所有流。
  - **生产影响**：只要有一路摄像头因网络异常卡在停止阶段，全站其他所有摄像头的增删改查、重启操作全部阻塞等待；服务关闭耗时线性放大。
  - **修复建议**：拆分为按 `stream_id` 细粒度加锁，重型启停动作移出全局锁，`stop_all()` 改为并发执行。

- [ ] **[P1] 2.5 单进程 GIL 扩展墙、BGR24 多次拷贝、PIL 中文渲染风暴与占位图码率浪费** *(部分裁剪：多进程 Worker 架构标记 **Won't Fix**，后续仅做中文贴图缓存与占位图降帧率等轻量优化)*
  - **位置**：[renderer.py](../backend/src/cv_stream_base/core/pipeline/renderer.py#L50-L115)、[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py#L300-L303)、[video_publisher.py](../backend/src/cv_stream_base/core/publish/video_publisher.py#L421-L435)
  - **问题描述**：每路 4 个 Python 线程 + 1 个 FFmpeg 子进程在单进程内争抢 GIL；每路 720p@12fps 经管道传输 33.2 MB/s 未压缩 BGR24 且单帧经历 4~6 次全图拷贝；`_draw_unicode_batch()` 每个检测框都要执行 `BGR→RGB→PIL Image→两次 multiline_textbbox→RGB→BGR`；断流保活期间仍按满帧率、满码率编码占位图。
  - **生产影响**：16 路并发时 CPU 与内存带宽迅速饱和，中文检测框密集场景出现严重掉帧。
  - **修复建议**：使用 `frame.reformat(w, h, "bgr24")` 单步缩放转换；预渲染并缓存常用中文标签贴图（Atlas/LRU Cache）直接做 ROI 贴合；断流占位期间降帧率推流；长远采用多进程 Worker 架构突破 GIL。

- [x] **[P1] 2.6 推理层同步阻塞、16 连接池上限、无背压/批处理及图片炸弹风险** *(已修复：4xx 与解析异常不触发共享熔断器，支持 `max_connections`/`max_concurrency` 信号量背压，解码前校验图像分辨率上限)*
  - **位置**：[http_client.py](../backend/src/cv_stream_base/inference/http_client.py#L51-L81)、[http_client.py](../backend/src/cv_stream_base/inference/http_client.py#L115-L165)、[registry.py](../backend/src/cv_stream_base/inference/registry.py#L320-L354)
  - **问题描述**：同步 `httpx.Client` 硬编码 `max_connections=16`；`acquire_runtime` 无并发信号量背压，GPU 变慢时所有路同时编码并排队超时；无总请求 deadline（慢速响应可无限拖死）；`cv2.imdecode` 只限 10MB 压缩体积不限解码分辨率；4xx/JSON 畸形错误也会触发共享熔断器误杀全部摄像头，且熔断器状态未暴露到指标。
  - **生产影响**：多路共享推理节点时线程饥饿或雪崩，易受畸形响应与解压炸弹影响。
  - **修复建议**：连接池与最大并发度可配置化并加背压信号量；增加总请求超时与图像像素上限校验；区分传输/5xx 与 4xx/解析异常，将熔断器状态写入 `/api/metrics`。

- [ ] **[P2] 2.7 其他管线次要性能与清理瑕疵**
  - **位置**：[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L463)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L103-L121)、[publisher.py](../backend/src/cv_stream_base/mock_rtsp/publisher.py#L80-L117)、[publisher.py](../backend/src/cv_stream_base/mock_rtsp/publisher.py#L219-L239)
  - **问题描述**：`get_meta()` 会在请求路径同步 `subprocess.run` 探测编码器（极端阻塞 20s）；`ScopedLogger` 每次打日志先做栈回溯与 `Path.resolve()`；`MockRtsp` 启停存在进程竞态且每帧重绘静态背景网格。
  - **生产影响**：首屏加载偶发慢响应，高频日志与 Mock 压测产生不必要 CPU 开销。
  - **修复建议**：启动时后台预热编码器探测结果；将栈回溯移至去重与开关判定之后；预缓存 Mock 背景画布并修补进程句柄同步。

---

## 三、存储、日志与 7×24 磁盘耗尽隐患

- [x] **[P0] 3.1 Docker 全服务无日志轮转 + L1/L3/Incident 日志零磁盘配额** *(已修复：`docker-compose.yml` 全服务已加 `json-file` 轮转，L1/L3 日文件设 200MB 上限，`incidents` 限制最多保留 500 个文件)*
  - **位置**：[docker-compose.yml](../docker-compose.yml)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L714-L748)
  - **问题描述**：`docker-compose.yml` 4 个服务均未配置 `logging` 轮转（默认 `json-file` 无限增长）；后端只有 L2 dev 日志限制了 `max_file_mb=50`，而 L1 `biz/*.jsonl`、L3 `ai/*.jsonl` 与 `ai/incidents/*.json` 均无大小上限和总配额，且 `incidents` 每 30s 生成独立小文件，16 路故障风暴一天可产生超过 9 万个文件。
  - **生产影响**：7×24 无人值守场景或设备断网故障风暴下，工控机磁盘会被迅速写满导致系统崩溃。
  - **修复建议**：为所有 Docker 容器补充 `json-file` `max-size`/`max-file`；为 L1/L3 增加单日文件大小上限与全局磁盘占用熔断清理；将 incident 从零碎单文件改为按天追加或受控滚动上限。

- [x] **[P1] 3.2 关键业务告警事件与 Debug 日志共用 4096 队列，满队时静默丢告警** *(已修复：`record_event()` 改用独立高优 `_event_queue` 并在写循环优先排空入库)*
  - **位置**：[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L219)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L598-L607)
  - **问题描述**：`record_event()` 将需要入库 `events` 表的核心业务告警塞入与普通 `dev_debug`/`dev_info` 相同的有界队列（`maxsize=4096`）。
  - **生产影响**：磁盘写入抖动或日志滚动时队列打满，关键工业告警事件会被静默丢弃且无告警。
  - **修复建议**：将告警事件持久化通道与普通开发日志队列隔离（独立高优先级队列或单独持久化通道），丢弃日志时输出明确计数指标。

- [ ] **[P1] 3.3 SQLite 永不缩容、单条日志 Commit 写放大与缺失完整性恢复机制**
  - **位置**：[database.py](../backend/src/cv_stream_base/core/storage/database.py#L105-L183)、[database.py](../backend/src/cv_stream_base/core/storage/database.py#L255-L280)
  - **问题描述**：未设置 `auto_vacuum`，也从未执行 `VACUUM` 或 `PRAGMA wal_checkpoint(TRUNCATE)`，删完过期数据后 `.db` 与 `.db-wal` 文件永不缩小；每条日志单独 `INSERT + commit()` 写放大严重；缺少启动 `PRAGMA quick_check` 与在线 `.backup` 机制。
  - **生产影响**：数据库文件只增不减，工控机 eMMC/SD 卡闪存寿命加速消耗，意外断电后缺乏自检恢复路径。
  - **修复建议**：在 `LogHub` 写线程合并批量事务提交；定期执行 `wal_checkpoint(TRUNCATE)` 与空闲 `VACUUM`（或启用增量 `auto_vacuum`）；增加启动完整性校验与自动热备份。

- [ ] **[P1] 3.4 `biz_logs` 缺 `ts DESC` 独立索引与午夜清理同步大事务阻塞** *(部分修复：已补充 `idx_biz_logs_ts` 独立索引；午夜分批清理待后续按需优化)*
  - **位置**：[database.py](../backend/src/cv_stream_base/core/storage/database.py#L140-L148)、[database.py](../backend/src/cv_stream_base/core/storage/database.py#L282-L328)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L680-L687)
  - **问题描述**：`query_biz_logs()` 默认按 `ts DESC LIMIT ?` 查询但缺少 `biz_logs(ts DESC)` 独立索引，触发全表扫描与临时排序；午夜过期清理在 `_writer_loop` 内同步执行单事务全量 `DELETE` 和 5 目录遍历删除。
  - **生产影响**：日志积累后前端查历史卡顿，午夜清理期间整个写入队列堵塞。
  - **修复建议**：补充 `biz_logs(ts DESC)` 索引；将过期清理改由低优先级后台任务分批 `DELETE`（如每次 1000 行）并让出锁。

- [ ] **[P2] 3.5 缺少数据库 Schema 版本控制与升级迁移系统** *(部分裁剪：Alembic 标记 **Won't Fix**，轻量基座按需用 `PRAGMA user_version`)*
  - **位置**：[database.py](../backend/src/cv_stream_base/core/storage/database.py#L102-L151)
  - **问题描述**：依赖零散的 `CREATE TABLE IF NOT EXISTS` 与 `PRAGMA table_info` + `ALTER TABLE` 硬编码修补，没有 `PRAGMA user_version` 或 Alembic 迁移记录。
  - **生产影响**：生产版本迭代升级表结构时极易发生字段兼容故障且无法回滚验证。
  - **修复建议**：引入基于 `PRAGMA user_version` 的有序迁移脚本体系或接入 Alembic。

- [ ] **[P2] 3.6 `LogHub` 上帝类与时区错位、去重失效及线程关闭竞态**
  - **位置**：[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L66-L75)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L438-L507)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L764-L824)、[database.py](../backend/src/cv_stream_base/core/storage/database.py#L402-L410)
  - **问题描述**：`LogHub`（1,142 行）混杂 L1/L2/L3 日志、SSE 广播、流指标与 DB 写入且单条错误写 6~8 处；日志文件按本地时间命名却按 UTC 算过期；`dedup_key` 含动态 `{exc}` 文本导致错误风暴去重失效；`AppDatabase.close()` 跨线程关闭其他线程的 SQLite 连接；`close()` 未清理全局 `loggerDict` 与已关闭的 SSE event loop。
  - **生产影响**：单测与热重载场景下出现句柄异常与内存泄漏，UTC+8 跨午夜保留天数差一天。
  - **修复建议**：按职责拆分子模块；统一使用带时区日期计算；去重键基于错误码与模板而非动态异常文本；由连接所属线程或引用计数安全关闭 DB 句柄。

---

## 四、工业场景核心能力、规则引擎与 API/SSE 缺陷

- [x] **[P0] 4.1 `/api/health` 在 `degraded` 时仍返回 HTTP 200（假绿健康检查）** *(已修复：核心依赖异常时返回 `503 Service Unavailable`)*
  - **位置**：[main.py](../backend/src/cv_stream_base/main.py#L146-L172)、[docker-compose.yml](../docker-compose.yml#L55)
  - **问题描述**：当 `db_ok=False` 或 `log_writer_alive=False` 时，`/api/health` 虽然在 JSON 中标出 `"status": "degraded"`，但 HTTP 状态码依然是 `200`；Docker healthcheck 仅判断 `urlopen` 是否抛出异常。
  - **生产影响**：数据库损坏或后台日志线程崩溃后，容器编排器依然认为服务健康，不会触发告警或自动重启恢复。
  - **修复建议**：拆分 `/api/health/live` 与 `/api/health/ready`，核心依赖异常时 `/api/health`（或 readiness）返回 `503 Service Unavailable`。

- [ ] **[P1] 4.2 零工业外部联动输出且无告警抓拍存图/录像切片** *(部分修复/延后：`StreamPipeline` 已支持可选告警抓拍存图 `alert_snapshots_enabled` 并回填 `events.image_path`；具体 PLC/Webhook/MQTT 协议留待业务项目按需接入)*
  - **位置**：[database.py](../backend/src/cv_stream_base/core/storage/database.py#L136)、[runner.py](../backend/src/cv_stream_base/core/pipeline/runner.py#L207-L236)
  - **问题描述**：告警只进 SSE 和 SQLite，没有任何 Webhook、MQTT、Modbus/S7/OPC-UA PLC 输出或声光报警联动；`events.image_path` 字段长期闲置为 `None`，告警瞬间未保存原始图/渲染图/前后 N 秒短视频片段。
  - **生产影响**：无法接入工厂 MES/SCADA/PLC 产线停机控制，事后追溯缺乏现场图像取证。
  - **修复建议**：增加可插拔告警 Sink（Webhook / MQTT / PLC）；触发高优先级告警时异步保存带时间戳的抓拍快照并回填 `events.image_path`。

- [ ] **[P1] 4.3 规则 FSM 状态全内存丢失，多路协调器存在并发竞态与时间戳错位**
  - **位置**：[state_machine.py](../backend/src/cv_stream_base/rules/state_machine.py#L177-L189)、[coordinator.py](../backend/src/cv_stream_base/rules/coordinator.py#L104-L186)
  - **问题描述**：1）所有 FSM 状态、周期计数与冷却计时全在内存中，重启进程、修改任意摄像头配置或修改任意一条多路规则都会把全部多路规则重建并清零所有正在进行的 SOP 状态与冷却；2）`RuleCoordinator` 在锁外读取 `latest_view` 与推送 `RuleStateHub`，不同摄像头线程可乱序覆盖状态；3）`self._latest` 无过期 TTL，断流相机旧结果永久参与协同；4）跨路时间窗口使用本机到达时间而非帧采集/RTP 时间戳。
  - **生产影响**：配置变更引发重复告警风暴、在制工步丢失、跨路延迟场景产生误判或漏判。
  - **修复建议**：将关键 FSM 状态与冷却时间戳持久化到 SQLite；按单条规则增量更新而非全量重置；为 `_latest` 增加 TTL 并在同一把锁内完成快照捕获与发布排序。

- [x] **[P1] 4.4 服务更新与新建流之间存在 TOCTOU 竞态（击穿三层模式兼容契约）** *(已修复：`PipelineManager.apply_services_update()` 在统一 `_op_lock` 临界区内原子完成校验、热重载与持久化)*
  - **位置**：[routes_streams.py](../backend/src/cv_stream_base/api/routes_streams.py#L81-L98)、[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L142-L182)
  - **问题描述**：`update_inference_services` 校验完后释放 `manager._op_lock`，再更新 `registry` 和 `db`；并发的 `POST /api/streams` 可在该窗口期内按旧服务配置通过校验并绑定到一个正被删除或切换 `json`/`image` 模式的服务。
  - **生产影响**：破坏三层模式兼容契约，导致运行期流与规则不匹配或引用悬空服务 ID。
  - **修复建议**：将服务校验、注册表更新与持久化全部纳入统一写锁原子事务内执行。

- [ ] **[P1] 4.5 SSE 广播队列被吵闹流挤丢告警、忽略 `Last-Event-ID` 与全局计数串扰**
  - **位置**：[routes_logs.py](../backend/src/cv_stream_base/api/routes_logs.py#L27-L29)、[routes_logs.py](../backend/src/cv_stream_base/api/routes_logs.py#L90-L164)、[hub.py](../backend/src/cv_stream_base/core/logging/hub.py#L506-L520)
  - **问题描述**：`emit_biz` 把全站所有流的日志先推入每个订阅者的 256 长度队列，再在消费侧按 `stream_id` 过滤；同时忽略客户端重连携带的 `Last-Event-ID`；`_active_sse_subscribers` 为进程模块级全局变量。
  - **生产影响**：某一路故障刷屏会挤掉其他单路订阅窗口的实时告警；网络闪断重连必丢中间事件。
  - **修复建议**：将 `stream_id`/级别过滤前置到 `LogHub` 分发前；支持根据 `Last-Event-ID` 从内存环形缓冲或 DB 补发断点消息；把连接计数挂在 `app.state` 实例上。

- [x] **[P1] 4.6 接口异常处理与清理不一致（500 泄漏、停用流孤立状态、非原子导入）** *(已修复：`POST /restart` 禁用流返回 400 `BAD_REQUEST`，`delete_stream()` 无条件清理 `RuleCoordinator` 与 `RuleStateHub`)*
  - **位置**：[routes_streams.py](../backend/src/cv_stream_base/api/routes_streams.py#L320-L333)、[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L328-L341)、[manager.py](../backend/src/cv_stream_base/core/pipeline/manager.py#L383-L403)
  - **问题描述**：`POST /api/streams/{id}/restart` 遇禁用流未捕获 `ValueError` 直接返回 `500`；`delete_stream()` 遇到未运行流时不清理 `rule_coordinator` 与 `rule_state_hub`，也不校验是否被多路规则引用；`import_streams()` 逐条创建非原子，中途失败会残留半截数据。
  - **生产影响**：正常业务操作触发 500 错误、已删摄像头幽灵状态残留、批量导入失败难以回滚。
  - **修复建议**：捕获 `ValueError` 映射为 400/409；删除流时无条件清理相关规则状态并校验引用完整性；为批量导入提供事务预检与失败回滚。

- [ ] **[P2] 4.7 API 契约规范化与扩展性细节债** *(部分修复：通用 `503` 已映射 `SERVICE_UNAVAILABLE`，`RuleStateSnapshot.fingerprint()` 已改用递归 JSON 序列化，`create_app()` 已补齐自定义驱动/单流/跨流规则与叠加图层注入钩子；全站分页与 `response_model` 暂缓)*
  - **位置**：[responses.py](../backend/src/cv_stream_base/api/responses.py#L39-L44)、[responses.py](../backend/src/cv_stream_base/api/responses.py#L101)、[routes_logs.py](../backend/src/cv_stream_base/api/routes_logs.py#L179-L260)、[state_machine.py](../backend/src/cv_stream_base/rules/state_machine.py#L145)
  - **问题描述**：全站列表/日志接口均无分页；`ApiResponse[T]` 未作为 `response_model` 导致 `/openapi.json` 响应结构全空；创建流返回 200 而非 201；所有 503 统一映射成 `SSE_SUBSCRIBER_LIMIT`；`/docs` 无关闭开关；`create_app` 缺少自定义规则注入钩子；`RuleStateSnapshot.fingerprint()` 遇到嵌套 list/dict 会抛 `TypeError`。
  - **生产影响**：大数据量查询内存/响应膨胀、SDK 自动生成不可用、外部自定义规则扩展受阻。
  - **修复建议**：补齐分页参数与 `response_model`；修正状态码映射；增加 `extra_single_rules`/`extra_multi_rules`；对 `fingerprint()` 做递归序列化。

---

## 五、前端、WebRTC 与 Electron 桌面端短板

- [ ] **[P1] 5.1 Electron 仅为空壳浏览器：无后端托管、无崩溃自愈、无单实例锁、未签名** *(部分修复/裁剪：已补单实例锁 `requestSingleInstanceLock` 与 `render-process-gone` 限频自动重载；一体包托管后端/Apple 公证/自动更新/多屏墙标记 **Won't Fix**)*
  - **位置**：[main.cjs](../frontend/electron/main.cjs#L11)、[main.cjs](../frontend/electron/main.cjs#L288-L353)、[package.json](../frontend/package.json#L42-L68)、[api.ts](../frontend/src/sdk/api.ts#L15-L22)
  - **问题描述**：打包后的桌面端不拉起也不管理 FastAPI 和 MediaMTX，默认硬编码连接 `127.0.0.1:8000`；未监听 `render-process-gone` / `unresponsive` 做自动重载；无 `requestSingleInstanceLock`、无 `electron-updater`、macOS `"identity": null` 未签名公证；仅支持单窗口，无法做多屏电视墙。
  - **生产影响**：客户双击安装 DMG/EXE 后直接断连不可用；7×24 运行一旦渲染进程 GPU OOM 即永久白屏；多开实例会抢占声卡与解码资源。
  - **修复建议**：明确桌面端定位（独立一体包则托管后端+MediaMTX 子进程与健康检查，纯客户端则提供首次引导页）；增加崩溃自动重载、单实例锁与代码签名流水线。

- [ ] **[P1] 5.2 Electron CSP 薄弱、WHEP IPC 代理可内网探测、权限一刀切拒绝** *(部分修复：`setPermissionRequestHandler` / `setPermissionCheckHandler` 已显式放行 `fullscreen` 与 `clipboard-sanitized-write`)*
  - **位置**：[index.html](../frontend/index.html#L6-L9)、[main.cjs](../frontend/electron/main.cjs#L63-L81)、[main.cjs](../frontend/electron/main.cjs#L251-L286)、[main.cjs](../frontend/electron/main.cjs#L335-L336)
  - **问题描述**：CSP 含 `script-src 'unsafe-inline'` 与通配 `connect-src http: https: ws: wss:`；`whep:post`/`whep:delete` 仅拦截 link-local IP，未绑定到用户配置的服务端/MediaMTX Origin；`setPermissionRequestHandler` 无条件返回 `false`，导致复制错误码与全屏等正当 Web API 可能静默失败。
  - **生产影响**：若出现 XSS 可通过主进程代理探测内网任意端口，同时破坏部分前端交互体验。
  - **修复建议**：移除 `'unsafe-inline'` 并收窄 `connect-src`；WHEP IPC 严格校验目标必须匹配已配置的 MediaMTX 地址；在权限处理器中显式放行 `fullscreen` 与 `clipboard-sanitized-write`。

- [ ] **[P1] 5.3 WebRTC/WHEP 网络脆弱性、重连风暴与多路显存爆炸** *(部分裁剪：内网直连暂缓 STUN/TURN 与 HLS 降级)*
  - **位置**：[whepClient.ts](../frontend/src/sdk/whepClient.ts#L50-L52)、[useWhepPlayer.ts](../frontend/src/sdk/useWhepPlayer.ts#L112-L120)、[StreamWall.tsx](../frontend/src/components/StreamWall.tsx#L341-L390)、[App.tsx](../frontend/src/App.tsx#L508-L524)
  - **问题描述**：写死 `iceServers: []` 且无 HLS 降级；重连退避无随机抖动（Jitter）、无最大重试上限、无 `visibilitychange` 后台暂停；双击放大单路时其余格子仅 `display: none`，底层 WebRTC 仍在持续硬解；`workstation-cards` 模式直接把全部摄像头无上限同时挂载。
  - **生产影响**：跨 VLAN/NAT/禁 UDP 内网直接黑屏；服务重启引发全屏同步重连风暴；12 路以上工位卡片模式极易打爆浏览器硬解槽位与显存导致标签页崩溃。
  - **修复建议**：支持配置 STUN/TURN 并接入 HLS 兜底；退避增加 ±30% Jitter 与页面不可见暂停解码；放大单路或切出视图时暂停/降级后台 PeerConnection；为 `workstation-cards` 增加分页或可见区懒挂载。

- [x] **[P1] 5.4 `useBizLogStore` 连续 5 次快速失败后 SSE 永久停止重连** *(已修复：改为 30s 慢速保活重试，并在 `BizLogPanel` 增加手动「重新连接」按钮)*
  - **位置**：[useBizLogStore.ts](../frontend/src/stores/useBizLogStore.ts#L142-L164)
  - **问题描述**：当 `MAX_CONSECUTIVE_FAST_FAILURES = 5`（2 秒内连续失败 5 次，如后端重启耗时 8 秒或网关短暂 502）触发后，store 会彻底放弃重连并置为 `disconnected`，而 `BizLogPanel` 界面上没有提供任何手动重连按钮。
  - **生产影响**：后端短暂重启后，前端实时日志与语音播报永久断联，无人值守大屏无法自愈。
  - **修复建议**：改为带上限的长周期慢速保活重试（如每 30s 探测一次），并在 `BizLogPanel` 状态栏增加显式「重新连接」按钮。

- [ ] **[P1] 5.5 语音播报在离线工控机与无人值守大屏易静默失效**
  - **位置**：[VoiceAnnouncer.ts](../frontend/src/voice/VoiceAnnouncer.ts#L55-L59)、[providers.ts](../frontend/src/voice/providers.ts#L114-L259)、[main.cjs](../frontend/electron/main.cjs#L145-L248)
  - **问题描述**：Web Speech 优先级高于 Electron 原生 TTS，在离线 Linux 工控机上 `getVoices()` 为空会先死等 15 秒超时才降级，且未优先过滤 `localService === true`；Windows 原生 TTS 每句冷启动一次 `powershell.exe`；后端 TTS（`audio_url`）仅为空壳占位；开机自启无人点击的大屏触发浏览器自动播放拦截时，`BeepFallbackProvider` 直接静默返回成功而不提示。
  - **生产影响**：关键安全告警在无人值守监控室完全无声且无任何 UI 告警提示。
  - **修复建议**：在 Electron 环境优先使用原生 TTS 或实现轻量后端 TTS 服务；检测 `AudioContext.state === "suspended"` 或 `NotAllowedError` 时在顶栏弹出醒目的「声音已被浏览器拦截，点击解锁」横幅。

- [ ] **[P2] 5.6 React 全树 3 秒轮询重渲染、未虚拟化日志与巨型配置组件状态债**
  - **位置**：[App.tsx](../frontend/src/App.tsx#L257-L259)、[StreamPlayer.tsx](../frontend/src/components/StreamPlayer.tsx#L63)、[BizLogPanel.tsx](../frontend/src/components/BizLogPanel.tsx#L347-L364)、[StreamConfigWorkspace.tsx](../frontend/src/components/StreamConfigWorkspace.tsx#L259)、[StreamConfigWorkspace.tsx](../frontend/src/components/StreamConfigWorkspace.tsx#L378-L404)
  - **问题描述**：每 3s `refreshStreams()` 替换完整 `streams` 数组，导致未 `memo` 且全量订阅 `s.streams` 的组件树每 3 秒全量重渲染；`BizLogPanel` 每来一条 SSE 对最多 500 条非虚拟化 DOM 全量重算重渲（卡片模式还乘以 N）；`RuleStateCompactBar` 订阅全量 `statesByKey` 并各自跑 1s 定时器；`StreamConfigWorkspace`（694 行，18 个 `useState`）多路串行保存非原子，且草稿缓存永不失效。
  - **生产影响**：多路高日志频率下页面 CPU 占用飙升、操作卡顿，多端协作改配置易互相覆盖。
  - **修复建议**：使用细粒度 Zustand selector + `React.memo` 隔离单路数据；日志列表接入虚拟滚动；拆分 `StreamConfigWorkspace` 状态与子表单，支持服务端版本号/ETag 冲突提示。

---

## 六、基础设施、CI/CD、测试与文档治理倒挂

- [ ] **[P1] 6.1 Docker 部署与文档严重脱节（无 GPU 透传、旁路 `/whep/` 反代、容器安全加固缺失）**
  - **位置**：[docker-compose.yml](../docker-compose.yml)、[nginx.conf](../infra/frontend/nginx.conf#L1-L83)、[Dockerfile](../infra/backend/Dockerfile#L6)
  - **问题描述**：文档宣传 `NVENC / QSV` 自动硬件编码，但 `docker-compose.yml` 未配置 GPU 或 `/dev/dri` 透传且镜像仅装默认 Debian `ffmpeg`，容器部署只能退回 CPU 软编；`docker-compose.yml` 硬编码 `http://127.0.0.1:8889` 导致 Nginx 的 `/whep/` 反代形同虚设，HTTPS 下必报 Mixed Content；未配置 TLS、无 `cpus`/`pids_limit`/`cap_drop`/`no-new-privileges`，MediaMTX 以 root 运行。
  - **生产影响**：Docker 生产部署性能远低于预期，HTTPS 反向代理场景下视频流无法播放。
  - **修复建议**：提供 GPU/QSV compose override 模板；支持相对路径 `/whep` 代理与 TLS 配置示例；补齐容器资源限制与最小权限加固。

- [ ] **[P1] 6.2 零 CI/CD 流水线，全靠本地可绕过的 Git Hook** *(**Won't Fix**：项目定位为纯本地离线交付，不引入远端 CI)*
  - **位置**：[Makefile](../Makefile)
  - **问题描述**：仓库无 `.github/workflows`、`.gitlab-ci.yml` 或任何远端 CI，所有门禁依赖开发者手动执行 `make install-hooks`（且 `--no-verify` 可直接跳过）；无自动 Docker 镜像构建、Electron 跨平台打包、SBOM 与漏洞扫描（`pip-audit`/`pnpm audit`/`trivy`）。
  - **生产影响**：多人协作与版本发布缺乏可靠的质量防线与供应链安全审计。
  - **修复建议**：建立标准 CI 流水线强制执行前后端 lint/typecheck/test、Docker 构建验证与依赖安全扫描。

- [ ] **[P1] 6.3 测试覆盖严重偏科（全部靠 Mock，缺前端组件、Electron 与真实流 E2E/压测）** *(**Won't Fix / 延后**：基座阶段不引入重型 Playwright/Electron E2E 套件)*
  - **位置**：[package.json](../frontend/package.json)、[conftest.py](../backend/tests/conftest.py#L68)
  - **问题描述**：前端 6 个单测全是纯逻辑/Store Mock 测试，React UI 组件（`.tsx`）与 `useWhepPlayer` **0% 覆盖**，Electron 主进程/预加载脚本 **0% 运行时测试**（仅做 `node --check` 语法检查）；后端虽有 18 个测试文件，但全部基于 Mock，**零真实 RTSP/FFmpeg/MediaMTX 端到端测试**、零多路 7×24 烤机/内存泄漏压测、零进程强杀/磁盘满容灾测试、零旧库升级测试。
  - **生产影响**：真实多媒体链路、IPC 安全边界与长期运行稳定性完全处于「测试盲区」。
  - **修复建议**：引入 `@testing-library/react` 与 Playwright/Electron E2E；搭建基于 `docker-compose`（MediaMTX + mock-rtsp）的真实链路集成测试与多路烤机脚本。

- [ ] **[P2] 6.4 镜像臃肿未锁版本、手搓监控指标残缺及文档漂移** *(延后：不锁死 sha256 digest 也不引入 `prometheus_client`，按需对齐文档与精简镜像)*
  - **位置**：[Dockerfile](../infra/backend/Dockerfile)、[Dockerfile](../infra/mock-rtsp/Dockerfile#L15-L19)、[main.py](../backend/src/cv_stream_base/main.py#L179-L259)、[usage-guide.md](../docs/usage-guide.md#L330)
  - **问题描述**：后端镜像打进了 3 份 FFmpeg（apt `ffmpeg` + `imageio-ffmpeg` + `av`）且残留 `uv`；`mock-rtsp` 镜像安装了全套 FastAPI/OpenCV 后端依赖；所有基础镜像均使用浮动 tag；`/api/metrics` 仅手搓 9 个指标，与 `usage-guide.md` 声称导出的「采样/推流 FPS、重连数」严重不符；全仓 2,693 行规范文档的投入度与工业基建实际成熟度明显倒挂。
  - **生产影响**：镜像体积膨胀与构建不可复现，现场运维缺乏关键指标排查，文档误导使用者。
  - **修复建议**：采用多阶段构建并精简重复 FFmpeg/依赖，锁定镜像 digest；接入 `prometheus_client` 补全帧率/重连/队列/熔断指标并同步修正文档。
