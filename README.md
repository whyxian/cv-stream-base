# cv-stream-base（视觉流基座）

> 完整操作、二次开发与生产部署指南请阅读：**[使用指南（docs/usage-guide.md）](docs/usage-guide.md)**

面向工业视觉项目（YOLO 动作识别、表面缺陷检测等）的**可复用全栈项目脚手架模板**，开箱即用封装了核心通用能力：

1. **RTSP 视频流拉取与预处理模块（`RtspStream`）**：基于 PyAV（FFmpeg C 绑定），支持链式配置帧率（如 25FPS → 12FPS 按需降帧解码）、分辨率、长宽比模式（`letterbox` / `center_crop` / `stretch` / `keep`）、TCP 传输防花屏、假死超时检测与指数退避自动重连。
2. **MediaMTX + FFmpeg 视频推流模块（`VideoPublisher`）**：非阻塞“丢旧保新”异步推送，支持硬件编码器自动探测（`h264_nvenc` / `h264_qsv` / `h264_videotoolbox` / `libx264`）、断帧保活与进程崩溃自拉起；前端通过 MediaMTX 原生 WebRTC（WHEP）零插件低延迟观看，支持多人同时看、2~4 路平滑扩展至 10+ 路。
3. **推理服务池与双模式图层化渲染（`inference/` + `FrameRenderer`）**：
   - 物理算法服务作为一等实体（`inference_services`）独立持久化与管理，支持 `json` / `image` 双输出模式与 `ManagedInferenceProxy` 零重启热切换。
   - 驱动级多语言展示映射表（`DISPLAY_MAP`）就近定义在驱动旁，统一将原始 `label` / `state` 翻译为 `display_label` / `display_state` 与框色，再由可组合的 `OverlayLayer`（`BBoxLayer` + `HudLayer`）完成叠加绘制。
4. **单流 / 跨摄像头后处理规则引擎与语音播报（`rules/` + `voice/`）**：
   - 推理客户端与后处理规则严格解耦：单流规则支持滑动窗口与连续帧防抖，跨摄像头规则支持多流状态同步与联动告警，并在前后端三层强制校验驱动模式与规则兼容性。
   - 规则引擎内置 `VoicePayload` 生成能力，复用全局 SSE 业务日志通道下发（历史回放自动剥离），前端提供 `AudioUrl -> Web Speech -> Electron 原生 TTS -> Beep` 四级跨端降级播报。
5. **三层日志体系（`LogHub`）**：
   - **第一层（现场业务日志 `logs/biz/`）**：中英双轨人话 + 统一错误码 + 排查建议，防刷屏去重、心跳保活、默认保存近 15 天（可按日期查询与下载），并通过 SSE 实时推送给前端日志框（刷新页面自动补发内存缓冲）。
   - **第二层（开发日志 `logs/dev/`）**：标准轮转 + gzip 压缩，支持 `app.log`（全量总表）、`error.log`（异常专表）、`modules/*.log`（按模块分表），三者均可在 `settings.yaml` 独立开关，默认全开。
   - **第三层（AI 诊断日志 `logs/ai/`）**：高信噪比 NDJSON 事件流，自动关联业务错误码、源码 `file:line`、脱敏后的配置、实时流指标快照、最近状态面包屑（`recent_breadcrumbs`）与完整堆栈；触发异常时自动在 `logs/ai/incidents/` 沉淀单个几 KB 的故障快照 JSON 包，直接喂给 AI 秒定位根因。
6. **Electron + React 战术监控台与 Mock RTSP 测试服务**：
   - 采用 Palantir 暗色战术设计系统，左侧 52px 导航 Rail 无缝切换**实时监控大屏**与 `/01 推理服务池`、`/02 摄像头接入`、`/03 跨摄像头联动` 三栏按比例配置工作台（自带实时 Inspector 与视频预览），并提供可复用的 `StreamPlayer` / `StreamWall` / `BizLogPanel` / `StreamLogCard` 组件。
   - 内置 `cv-mock-rtsp` 工具，支持把现场发来的 `.mp4/.avi/.mkv` 一键转为循环 RTSP 测试流（无视频素材时可自动生成合成流），并支持**断流故障注入**专门验证重连和日志链路。

---

## 目录结构

```text
cv-stream-base/
├── AGENTS.md                       # AI 与团队工程协作总入口（规范索引 + 本地门禁）
├── Makefile                        # 一键全栈校验（make check）与本地 Hook 安装
├── .githooks/                      # 纯离线 pre-commit / pre-push 自动代码门禁
├── docs/
│   ├── usage-guide.md              # 全栈使用指南（快速启动、控制台操作、算法接入与部署运维）
│   ├── video-pipeline-spec.md      # 视频流管线架构与编解码 / 渲染 / WebRTC 扩展指南
│   ├── backend-coding-spec.md      # 后端编码规范（Python / FastAPI / Pyright）
│   ├── frontend-coding-spec.md     # 前端编码规范（React / TS / Biome）
│   ├── FRONTEND-DESIGN.md          # 前端视觉设计规范（Palantir 工业暗色战术体系）
│   ├── code-commenting-spec.md     # 中文代码注释规范（开发与 AI 协作通用版）
│   ├── three-tier-logging-spec.md  # 三层日志体系通用规范与跨项目迁移指南
│   └── voice-announcement.md       # 跨端语音播报架构与后端 TTS 音频接口扩展指南
├── docker-compose.yml          # 一键起 MediaMTX + 后端 + Nginx 前端 + 可选 Mock RTSP 服务
├── mock_videos/                # 放入现场测试视频，自动转成 RTSP 流
├── infra/
│   ├── backend/Dockerfile      # 后端生产容器镜像（Python + FFmpeg + OpenCV）
│   ├── frontend/
│   │   ├── Dockerfile          # 前端多阶段构建（Node/pnpm + Nginx 非特权运行）
│   │   └── nginx.conf          # Nginx 静态托管、/api 与 SSE 反代及安全头配置
│   ├── mediamtx/mediamtx.yml   # 开启 RTSP / WebRTC(WHEP) / HLS
│   └── mock-rtsp/Dockerfile    # Mock RTSP 测试源容器镜像
├── backend/                    # Python (uv + FastAPI + PyAV + OpenCV + SQLite)
│   ├── config/settings.yaml    # 默认基础配置、推流参数、三层日志开关
│   ├── src/cv_stream_base/
│   │   ├── config.py           # 统一 Pydantic 配置模型（服务池 / 摄像头 / 规则）
│   │   ├── core/
│   │   │   ├── ingest/         # 拉流：RtspStream、图像比例变换
│   │   │   ├── publish/        # 推流：VideoPublisher (FFmpeg -> MediaMTX)
│   │   │   ├── pipeline/       # 双模式管线、图层化 FrameRenderer、多流管理器
│   │   │   ├── logging/        # 三层 LogHub、ErrorCode、自动脱敏
│   │   │   ├── storage/        # SQLite 持久化（服务池 / 摄像头 / 联动规则 / 业务日志）
│   │   │   └── i18n/           # 后端中英双语词典与语言协商
│   │   ├── inference/          # 【新项目扩展区】无状态推理驱动、DISPLAY_MAP、服务池注册表与热切换代理
│   │   ├── rules/              # 【新项目扩展区】单流防抖规则、跨摄像头联动规则与协调器
│   │   ├── mock_rtsp/          # 视频文件转 RTSP + 合成流 + 断流注入 CLI
│   │   └── api/                # REST CRUD + SSE 业务日志与元信息接口
│   └── tests/
└── frontend/                   # Electron + Vite + React 19 + TypeScript + Tailwind + Zustand
    ├── electron/               # Electron 主进程 & preload（含系统原生 TTS IPC 桥接）
    └── src/
        ├── i18n/               # 前端强类型中英双语词典
        ├── voice/              # 跨端语音播报队列与 4 级兼容降级驱动
        ├── sdk/                # REST 客户端、WebRTC WHEP 播放器 Hook
        ├── stores/             # 流状态 / 全局 SSE 日志 / 语音播报 / 规则状态 Store
        │   └── useRuleStateStore.ts
        └── components/         # 监控大屏组件 + 三栏配置工作台 + 语音控制浮层
            ├── ConfirmDialog.tsx
            ├── stream-config/  # 摄像头接入配置表单与工作区子组件
            └── workflow/       # 跨摄像头联动规则工作流节点与画布组件
```

---

## 快速启动

### 方式 A：全栈 Docker 一键部署（推荐，Web 端 + 桌面端均可直连）

```bash
# 1. 生产全栈启动（MediaMTX + Python 后端 + Nginx Web 前端）
#    若部署在局域网工控机上，设置 PUBLIC_HOST=<服务器局域网IP> 即可让局域网所有浏览器/Electron 播放 WebRTC
PUBLIC_HOST=127.0.0.1 docker compose up -d --build

# 2. 带 Mock RTSP 测试流一键启动（自动扫描 mock_videos/，空目录生成 2 路合成测试流）
PUBLIC_HOST=127.0.0.1 docker compose --profile mock up -d --build

# 如本机 8000 端口被占用，可通过环境变量自定义端口：
BACKEND_PORT=8001 WEB_PORT=5173 docker compose --profile mock up -d --build
```

启动后：
- **Web 浏览器**：直接打开 `http://<服务器IP>:5173`（Nginx 自动反代 `/api` 与 SSE 实时日志，免配置 IP）
- **Electron 桌面客户端**：打开打包好的客户端，填入 `http://<服务器IP>:8000` 即可连接
- **数据持久化**：三层日志保存在宿主机 `backend/logs/`，SQLite 数据库保存在 `backend/data/cv_stream.db`

---

### 方式 B：本地开发联调（前后端热重载）

#### 1. 启动流媒体网关 MediaMTX（以及可选 Mock RTSP）

```bash
# 仅启动 MediaMTX 网关（已有真实摄像头时）
docker compose up -d mediamtx

# 同时启动 MediaMTX + Mock RTSP（会自动扫描 mock_videos/，空目录则生成 2 路合成 RTSP 流）
docker compose --profile mock up -d mediamtx mock-rtsp
```

也可以本机命令行运行 Mock RTSP（需本机安装 `ffmpeg`）：

```bash
cd backend
# 把现场发的测试视频转成 RTSP 流（循环播放）
uv run cv-mock-rtsp --file ../mock_videos/line1_defect.mp4

# 扫描整个目录，并每 30 秒模拟断流 5 秒来测试重连与三层日志
uv run cv-mock-rtsp --dir ../mock_videos --synthetic-if-empty --drop-every 30 --drop-duration 5
```

### 2. 启动 Python 后端服务

```bash
cd backend
uv sync
uv run cv-stream-server
```

服务默认监听 `http://127.0.0.1:8000`，Swagger 接口文档位于 `http://127.0.0.1:8000/docs`。

### 3. 启动 Electron 前端监控台

```bash
cd frontend
pnpm install

# 启动 Electron 桌面端（开发热重载）
pnpm dev

# 或仅在浏览器中预览调试
pnpm dev:web

# 打包多平台桌面客户端（macOS / Windows / Linux）
pnpm package
```

---

## 核心模块使用示例

### 1. 独立使用 `RtspStream`（拉流）与 `VideoPublisher`（推流）

```python
from cv_stream_base.core.ingest import RtspStream
from cv_stream_base.core.publish import VideoPublisher

stream = (
    RtspStream("rtsp://admin:pass@192.168.1.10:554/stream1", stream_id="cam_01")
    .set_fps(12)
    .set_resolution(1280, 720)
    .set_aspect_mode("letterbox")  # keep | stretch | letterbox | center_crop
    .set_transport("tcp")
    .set_read_timeout(5.0)
    .set_reconnect(max_retries=-1, base_delay=1.0, max_delay=30.0, backoff=2.0)
    .start()
)

publisher = (
    VideoPublisher(stream_id="cam_01", mediamtx_rtsp_base="rtsp://127.0.0.1:8554")
    .set_fps(12)
    .set_resolution(1280, 720)
    .set_bitrate("2M")
    .set_encoder("auto")  # 自动探测 NVENC / QSV / VideoToolbox，回退 libx264
    .start()
)

print("前端播放地址:", publisher.get_play_urls())

while True:
    packet = stream.get_latest_frame(timeout=1.0)
    if packet is None:
        continue
    # ... 送算法处理 ...
    publisher.push(packet.image)
```

### 2. 基于本模板接入新算法项目

1. **注册无状态推理驱动（`backend/src/cv_stream_base/inference/`）**：
   - 使用 `@register_inference` 注册新驱动，声明 `output_mode`（`"json"` 或 `"image"`）、Pydantic 参数模型 `params_model` 与驱动专属多语言展示字典 `display_map: dict[str, DisplaySpec]`（将算法原始 `label` / `state` 映射为多语言展示文案与画框颜色）。
   - 若外部算法为标准 HTTP 接口，可直接使用内置的 `http_json` 或 `http_image` 驱动。
   - **JSON 模式**由 `ManagedInferenceProxy` 自动翻译 `display_label` / `display_state`，并交由内置图层化 `FrameRenderer`（`BBoxLayer` + `HudLayer`，可按需追加自定义 `OverlayLayer`）绘制；**Image 模式**直接透传算法渲染图。
2. **注册有状态后处理规则（`backend/src/cv_stream_base/rules/`）**：
   - 使用 `@register_rule` 注册单流规则（`StreamRule`）或跨摄像头联动规则（`MultiStreamRule`），通过 `supported_modes` 声明兼容的输出模式（`json` / `image`），利用 `SlidingWindowCounter` 做时序防抖，并通过 `AlgoAlert(voice=VoicePayload(...))` 产出业务告警与客户端语音播报。
3. **在界面完成服务注册与热绑定**：
   - 在前端左侧导航栏 `/01 推理服务池` 注册独立物理算法节点（如 `helmet_gpu_1`），再在 `/02 摄像头接入` 选择该服务与规则链即可零重启热生效（配置持久化于 SQLite `backend/data/cv_stream.db`）。

### 3. 三层日志使用规范

> 完整架构设计、字段 Schema、防风暴性能要求与跨项目迁移模板详见：[docs/three-tier-logging-spec.md](docs/three-tier-logging-spec.md)。

```python
from cv_stream_base.core.logging import ErrorCode

log = log_hub.get_logger("rtsp_ingest", stream_id="cam_01")

# 记录轻量状态面包屑（出错时会自动带入 AI 诊断快照）
log.breadcrumb("connecting", url=rtsp_url)

# 普通开发日志 -> 仅写 L2 Dev (app.log + modules/rtsp_ingest.log)
log.dev_info("Stream opened", fps=25)

# 业务异常 -> 一次调用自动分流 L1(业务文件+SSE) + L2(app+error+module) + L3(AI JSONL + Incident 快照包)
log.biz_error(
    "1号工位摄像头连接中断，正在重试",
    code=ErrorCode.RTSP_READ_TIMEOUT,
    dev_msg="Read timeout after 5.0s",
    context={"rtsp_url": rtsp_url},  # 自动脱敏密码
    exc=exc,
)
```

---

## 前端通用组件组合示例

在 `frontend/src/components/` 中可直接复用 4 个核心组件：

```tsx
// 场景 A：多宫格视频墙 + 右侧可切换/跟随焦点日志框
<StreamWall defaultLayout="2x2" activeStreamId={activeId} onActiveStreamChange={setActiveId} />
<BizLogPanel mode="switchable" activeStreamId={activeId} defaultFollowFocus />

// 场景 B：每个视频流自带专属独立日志框（可折叠）
<StreamLogCard streamId="cam_01" orientation="vertical" />

// 场景 C：单画面播放器 + 自定义业务告警浮层
<StreamPlayer
  streamId="cam_01"
  showSelector
  overlay={<div className="p-2 text-xs text-amber-300">今日告警：3 次</div>}
/>
```

---

## 国际化（i18n）支持

本项目内置前后端一体化国际化体系，默认支持 `zh-CN`（中文）与 `en-US`（英文），所有词条键遵循统一三段式 `<layer>.<domain>.<id>` 规范（`ui.*` / `log.*` / `api.*`）：

- **后端默认语言**：在 `backend/config/settings.yaml` 中配置 `locale: "zh-CN"`（或通过环境变量 `CV_LOCALE=en-US` 覆盖），控制落盘 L1 业务日志、L2 开发日志与脚手架绘制叠加层的默认语言。
- **REST API 与动态表单按请求语言返回**：前端自动在所有请求中附带 `Accept-Language` 头，后端据此动态返回对应语言的接口错误提示与 `/api/streams/meta` 算法参数表单 Schema（也可通过 `?lang=en-US` 覆盖）。
- **前端一键切换 + 实时/历史日志即时重渲染**：顶栏右上角提供 `中 / EN` 一键切换，持久化至 `localStorage`；L1 业务日志采用“默认语言文本 + 结构化 `message_key` / `message_params`”双轨落盘，切换语言时实时 SSE 日志与近 15 天历史复盘日志均会即时翻译。

---

## 编码规范与本地自动门禁（纯离线）

克隆项目到新机器或公司内网后，**首次执行一次**即可开启纯本地离线 Git Hook 自动校验（无需联网、不依赖 GitHub Actions）：

```bash
make install-hooks
```

- **`git commit` 时自动触发 `.githooks/pre-commit`**：按改动目录智能增量检查（改后端跑 `ruff + format + pyright`，改前端跑 `biome + tsc`）；
- **`git push` 时自动触发 `.githooks/pre-push`**：自动执行全栈 `make check`；
- **手动全量校验与格式化**：

```bash
# 一键全栈校验（后端 ruff + pyright + pytest，前端 biome + tsc + vite build）
make check

# 一键全栈自动格式化
make format
```
