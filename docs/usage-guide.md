# CV Stream Base 使用指南

> 本文档是 `cv-stream-base`（工业视觉流监控全栈脚手架）的**端到端操作与二次开发手册**，涵盖环境搭建、快速启动、控制台操作、新算法接入、生产部署安全加固及日常运维排障。

---

## 目录

1. [项目定位与核心架构](#1-项目定位与核心架构)
2. [环境准备与三种启动方式](#2-环境准备与三种启动方式)
3. [Mock RTSP 测试流与断流演练](#3-mock-rtsp-测试流与断流演练)
4. [监控控制台操作手册](#4-监控控制台操作手册)
5. [二次开发：接入你的视觉算法](#5-二次开发接入你的视觉算法)
6. [生产部署、安全加固与可观测性](#6-生产部署安全加固与可观测性)
7. [工程门禁与高频 FAQ](#7-工程门禁与高频-faq)

---

## 1. 项目定位与核心架构

`cv-stream-base` 面向工业现场的视觉流实时分析场景（安全帽/工服检测、工序动作流状态机、质检分流、表面缺陷识别、跨摄像头联动），开箱即用封装了 **RTSP 稳定拉流 → 推理服务池调度 → 后处理规则防抖与语音告警 → 图层化渲染 → FFmpeg/MediaMTX 低延迟 WebRTC 分发 → 三层日志排障** 的全链路能力。

```mermaid
flowchart LR
    Cam["工业摄像头 / Mock RTSP"] -->|"PyAV RTSP/TCP 降帧解码"| Ingest["RtspStream (丢旧保新)"]
    Ingest -->|"FramePacket"| Proxy["ManagedInferenceProxy"]
    Proxy -->|"http_json / http_image / 自定义驱动"| Svc["物理推理服务池 (inference_services)"]
    Proxy -->|"AlgoResult (含 DISPLAY_MAP 翻译)"| Rules["单流规则 + 跨摄像头 RuleCoordinator"]
    Rules -->|"AlgoAlert + VoicePayload"| LogHub["三层日志中枢 LogHub"]
    Rules -->|"AlgoResult"| Render["FrameRenderer (BBoxLayer + HudLayer)"]
    Render -->|"BGR 帧"| Pub["VideoPublisher (FFmpeg)"]
    Pub -->|"RTSP 推流"| MTX["MediaMTX 网关"]
    MTX -->|"WebRTC WHEP (~300ms) / HLS"| UI["React 监控大屏 / Electron 桌面端"]
    LogHub -->|"SSE 实时推送 + 历史剥离 voice"| UI
```

### 三大核心设计原则

1. **三一等实体独立持久化**：推理服务（`inference_services`）、摄像头（`streams`）、跨摄像头联动规则（`multi_stream_rules`）各自独立持久化于 SQLite（`backend/data/cv_stream.db`）。
2. **物理算力严格隔离**：多套同类模型以独立 `service_id` 注册（如 `helmet_gpu_0`、`helmet_gpu_1`），不做跨节点自动故障转移；摄像头通过 `ManagedInferenceProxy` 实现**零重启热切换**。
3. **三层模式兼容契约**：驱动声明 `output_mode`（`json` 或 `image`），规则声明 `supported_modes`，在**后端元信息 → 前端表单过滤 → 后端保存校验**三层强制对齐，杜绝配置错配。

---

## 2. 环境准备与三种启动方式

### 基础依赖

| 方式 | 必备环境 |
|---|---|
| **Docker 全栈部署（推荐）** | Docker 24+、Docker Compose v2 |
| **本地源码热重载开发** | Python 3.11+、`uv`、Node.js 20+、`pnpm`、本机 `ffmpeg`（或依赖内置 `imageio-ffmpeg`） |
| **开启离线代码门禁** | Git（首次克隆后在仓库根目录执行 `make install-hooks`） |

> [!TIP]
> 首次克隆仓库后建议立即执行一次：
> ```bash
> make install-hooks
> ```
> 开启 `.githooks/pre-commit`（按改动目录增量跑 `ruff`/`pyright`/`biome`/`tsc`）和 `.githooks/pre-push`（全量 `make check`）。

### 方式 A：全栈 Docker 一键启动（生产 / 局域网演示推荐）

```bash
# 1) 启动 MediaMTX + Python 后端 + Nginx Web 前端（仅本机访问）
PUBLIC_HOST=127.0.0.1 docker compose up -d --build

# 2) 局域网部署（替换为工控机/服务器真实局域网 IP，确保其他机器可播放 WebRTC）
PUBLIC_HOST=192.168.1.50 docker compose up -d --build

# 3) 附带 Mock RTSP 测试流一键启动（自动扫描 mock_videos/，空目录生成 4 路全场景合成流）
PUBLIC_HOST=127.0.0.1 docker compose --profile mock up -d --build
```

启动后访问：
- **Web 控制台**：`http://<服务器IP>:5173`（可通过 `WEB_PORT=8080` 自定义端口；Nginx 自动反代 `/api/`、SSE 与 `/whep/`）。
- **后端 API 文档**：`http://<服务器IP>:8000/docs`（可通过 `BACKEND_PORT=8001` 自定义端口）。
- **持久化目录**：数据库在 `backend/data/cv_stream.db`，三层日志在 `backend/logs/`。

### 方式 B：本地前后端热重载开发

1. **启动流媒体网关 MediaMTX（以及可选 Mock RTSP）**：
   ```bash
   docker compose up -d mediamtx
   # 或同时拉起 Mock RTSP：
   docker compose --profile mock up -d mediamtx mock-rtsp
   ```
2. **启动 Python 后端（默认监听 `http://127.0.0.1:8000`）**：
   ```bash
   cd backend
   uv sync
   uv run cv-stream-server
   ```
3. **启动前端（Browser 或 Electron 桌面端）**：
   ```bash
   cd frontend
   pnpm install

   # 仅浏览器调试（http://127.0.0.1:5173）
   pnpm dev:web

   # 或同时启动 Electron 桌面客户端（支持系统原生 TTS）
   pnpm dev
   ```

### 方式 C：打包 Electron 多平台桌面端

```bash
cd frontend
pnpm package
```
构建产物输出在 `frontend/release/`（macOS `.dmg`、Windows `.exe` NSIS、Linux `.AppImage`）。打开桌面端后，点击顶栏服务器地址按钮填入后端地址（如 `http://192.168.1.50:8000`）即可直连。

---

## 3. Mock RTSP 测试流与断流演练

无真实工业摄像头时，可用内置 `cv-mock-rtsp` 将现场视频循环转为 RTSP 测试流，或注入周期性断流专门验证断连重试与三层日志：

```bash
cd backend

# 1) 把单个测试视频转成循环 RTSP 流（推送到 mediamtx:8554/mock/<文件名>）
uv run cv-mock-rtsp --file ../mock_videos/line1_defect.mp4

# 2) 扫描整个 mock_videos/ 目录，空目录自动生成 2 路带时间戳的合成测试流
uv run cv-mock-rtsp --dir ../mock_videos --synthetic-if-empty

# 3) 断流故障注入演练：每 30 秒主动断流 5 秒，验证指数退避重连与 L1/L2/L3 日志
uv run cv-mock-rtsp --dir ../mock_videos --synthetic-if-empty --drop-every 30 --drop-duration 5
```

---

## 4. 监控控制台操作手册

控制台左侧 52px 战术导航栏提供 4 个核心视图：

### 1) 实时监控大屏
- **视频墙布局**：支持 `1x1` / `2x2` / `1+5`（主从聚焦）/ `3x3` 切换，采用 **FLIP 零重连动画**（切换主画面或双击放大不会断开其他路 WebRTC 连接）。
- **单路控制**：工具栏支持静音切换、本地 PNG 截图、手动重连（仅重连播放器）与**重启后端管线**（带二次确认弹窗）。
- **工作流状态机面板**：当摄像头绑定了 `action_sequence` 或 `qc_branch_flow` 等状态机规则时，卡片下方实时渲染紧凑进度条，点击可展开完整交互式 SVG 状态流转图。
- **双模式业务日志**：支持 `实时监控墙 + 可切换焦点日志面板` 或 `每路独立视频+日志卡片`，刷新页面自动补发最近记忆缓存且剥离历史语音。

### 2) `/01 推理服务池`
- 管理物理算法节点（新增、修改、启停、删除），支持 `mock_json`、`mock_image`、`http_json`、`http_image` 及自定义驱动。
- 右侧 **Inspector** 实时显示当前服务绑定的摄像头列表以及兼容的单流规则清单；若服务正被摄像头引用，后端会阻止误删或停用。

### 3) `/02 摄像头接入`
- **基础接入**：配置 `stream_id`（仅限 `a-zA-Z0-9_-`）、RTSP 地址（回显自动脱敏密码为 `***`）、采样帧率与缩放裁剪模式（`letterbox` / `center_crop` / `stretch` / `keep`）。点击 **测试连接** 会调用后端 `POST /api/streams/probe`（已有加密摄像头会自动携带 `stream_id` 还原已存密码探测），返回源分辨率、FPS 与编码格式。
- **重连与推流**：配置指数退避重连参数、推流分辨率、码率（如 `2M`、`4000k`，须为整数加可选 `k`/`M` 单位）及编码器（`auto` 会自动冒烟探测 `NVENC` / `QSV` / `VideoToolbox`，不可用回退 `libx264`）。
- **推理与规则**：选择绑定的推理服务，前端会自动过滤出兼容当前服务 `output_mode` 的单流规则；所有规则参数表单均由后端 Pydantic JSON Schema 动态生成。
- **批量保存与导入导出**：支持多路草稿同时编辑后一键批量保存，也支持全量配置 JSON 导入与导出（导出默认脱敏 RTSP 密码）。

### 4) `/03 跨摄像头联动`
- 创建跨摄像头协同规则（如 `multi_cam_co_alert` 至少勾选 2 路摄像头），当多路摄像头在时间窗内同时命中目标条件时，触发联动告警与紧急语音播报。

### 5) 顶栏实用功能
- **语音播报控制**：支持总开关、全局音量/语速调整、单流静音与播报范围切换（全部摄像头 / 仅当前焦点摄像头），按 `AudioUrl → Web Speech → Electron 原生 TTS → Beep` 四级降级。
- **中英一键切换**：右上角 `中 / EN` 切换立即同步重译界面与实时/历史业务日志（同时请求头附带 `Accept-Language` 获取本地化表单 Schema 与错误提示）。
- **服务器与 Token 连接**：点击顶栏服务器地址可切换远程后端（留空为 Nginx 同源 `/api` 模式），并在启用 `CV_API_TOKEN` 时输入校验 Token（通过 `GET /api/auth/verify` 实测校验连通性与密钥有效性）。

---

## 5. 二次开发：接入你的视觉算法

### 方式一：零代码接入外部 HTTP 推理服务（推荐快速联调）

无需改动基座代码，只需让你的算法服务（如 YOLO / Triton / FastAPI 推理节点）暴露以下任一 HTTP `POST` 接口，并在控制台 `/01 推理服务池` 选择 `http_json` 或 `http_image` 即可：

- **请求格式**：`multipart/form-data`
  - `image`: JPEG 二进制文件（`frame.jpg`）
  - `stream_id`: 摄像头 ID 字符串
  - `frame_id`: 递增帧号字符串
- **`http_json` 响应格式**（最大响应体限制 10MB）：
  ```json
  {
    "detections": [
      {
        "bbox": [120, 80, 260, 310],
        "label": "no_helmet",
        "state": "violation",
        "score": 0.92,
        "is_alert": true
      }
    ],
    "alerts": [
      {
        "level": "WARNING",
        "message": "检测到未佩戴安全帽",
        "detail": { "zone": "line_1" }
      }
    ],
    "extra": {}
  }
  ```
- **`http_image` 响应格式**：直接返回已由算法绘制好框/掩码的图像二进制（JPEG / PNG），基座解码后直接送入推流器。

### 方式二：在后端注册原生无状态推理驱动（`inference/`）

适合需要自定义 gRPC / 共享内存 / 本地 SDK 或定制 `DISPLAY_MAP` 展示字典的场景（完整模板见 [算法客户端与后处理规则扩展规范](./inference-and-rules-spec.md)）：

1. 在 `backend/src/cv_stream_base/inference/` 下新建驱动模块（如 `helmet_driver.py`），定义参数模型、`DISPLAY_MAP` 与客户端类：
   ```python
   from typing import Any

   from pydantic import BaseModel, Field

   from cv_stream_base.core.i18n import i18n_field_extra
   from cv_stream_base.core.ingest.models import FramePacket
   from cv_stream_base.core.pipeline.models import AlgoResult, Detection
   from cv_stream_base.inference.base import DisplaySpec

   class HelmetParams(BaseModel):
       endpoint: str = Field(
           default="http://127.0.0.1:9100/infer",
           json_schema_extra=i18n_field_extra("api.inference.http_url_title", "api.inference.http_url_desc"),
       )
       conf_threshold: float = Field(default=0.5, ge=0.05, le=0.99)

   HELMET_DISPLAY_MAP: dict[str, DisplaySpec] = {
       "no_helmet": DisplaySpec(
           labels={"zh-CN": "未戴安全帽", "en-US": "No Helmet"},
           color="#ff4136",  # 十六进制颜色，由 ManagedInferenceProxy 统一转为 BGR
       ),
   }

   class HelmetClient:
       def __init__(self, params: dict[str, Any]) -> None:
           self.cfg = HelmetParams.model_validate(params)

       def process(self, packet: FramePacket) -> AlgoResult:
           # 执行推理并返回原始 Detection(label="no_helmet", ...)
           ...

       def close(self) -> None:
           return None
   ```
2. 在 `backend/src/cv_stream_base/inference/__init__.py` 的 `BUILTIN_INFERENCE_SPECS` 中注册 `InferenceSpec(name="helmet_http", ..., params_model=HelmetParams, factory=lambda params: HelmetClient(params), output_mode="json", display_map=HELMET_DISPLAY_MAP)`，前端 `/01 推理服务池` 会自动渲染出你的参数表单。

### 方式三：扩展有状态后处理规则（`rules/`）与叠加图层（`OverlayLayer`）

- **单流 / 跨流规则**：在 `backend/src/cv_stream_base/rules/` 中实现 `StreamRule` 或 `MultiStreamRule` 协议，并在 `BUILTIN_SINGLE_RULE_SPECS` / `BUILTIN_MULTI_RULE_SPECS` 注册 `RuleSpec`（声明 `supported_modes` 如 `("json",)`）。利用内置的 `SlidingWindowCounter` 做时间窗防抖，并通过 `AlgoAlert(voice=VoicePayload(...))` 触发语音播报。
- **自定义画面图层**：实现 `OverlayLayer` 协议（`draw(self, canvas, packet, result, *, stream_name="") -> None`）并传入 `FrameRenderer(layers=[...])` 即可无侵入叠加自定义电子围栏、ROI 多边形或计数水印。
- **前后端国际化同步**：所有新增的 `ui.*` / `api.*` / `log.*` 词条键必须同步写入 `zh-CN` 与 `en-US` 词典，前后端测试会自动校验键集合与 `{param}` 占位符 100% 一致。

### 方式四：独立使用核心模块（`RtspStream` / `VideoPublisher` / `LogHub`）

若只需在新脚本中复用拉流、推流或三层日志模块：

```python
from cv_stream_base.core.ingest import RtspStream
from cv_stream_base.core.publish import VideoPublisher

stream = (
    RtspStream("rtsp://admin:pass@192.168.1.10:554/stream1", stream_id="cam_01")
    .set_fps(12).set_resolution(1280, 720).set_aspect_mode("letterbox").start()
)
publisher = (
    VideoPublisher(stream_id="cam_01", mediamtx_rtsp_base="rtsp://127.0.0.1:8554")
    .set_fps(12).set_resolution(1280, 720).set_bitrate("2M").set_encoder("auto").start()
)

while True:
    packet = stream.get_latest_frame(timeout=1.0)
    if packet is not None:
        publisher.push(packet.image)
```

三层日志调用示例（详见 [三层日志规范](./three-tier-logging-spec.md)）：

```python
from cv_stream_base.core.logging import ErrorCode

log = log_hub.get_logger("rtsp_ingest", stream_id="cam_01")
log.breadcrumb("connecting", url=rtsp_url)
log.dev_info("Stream opened", fps=25)
log.biz_error(
    "1号工位摄像头连接中断，正在重试",
    code=ErrorCode.RTSP_READ_TIMEOUT,
    dev_msg="Read timeout after 5.0s",
    context={"rtsp_url": rtsp_url},  # 自动脱敏密码
    exc=exc,
)
```

### 方式五：复用前端独立组件

前端可直接在自定义业务页面组合以下 4 个导出组件：

```tsx
// 1. 多宫格监控墙 + 可跟随焦点的实时业务日志面板
<StreamWall defaultLayout="2x2" activeStreamId={activeId} onActiveStreamChange={setActiveId} />
<BizLogPanel mode="switchable" activeStreamId={activeId} defaultFollowFocus />

// 2. 单路视频 + 自带折叠日志卡片
<StreamLogCard streamId="cam_01" orientation="vertical" />

// 3. 单路播放器 + 自定义业务叠加浮层
<StreamPlayer streamId="cam_01" showSelector overlay={<div className="p-2 text-xs">今日告警：3</div>} />
```

---

## 6. 生产部署、安全加固与可观测性

### 常用环境变量一览

| 环境变量 | 说明 | 默认值 |
|---|---|---|
| `PUBLIC_HOST` | 宿主机/服务器局域网 IP（用于 Docker 注入 `MTX_WEBRTCADDITIONALHOSTS` 与返回播放地址） | `127.0.0.1` |
| `CV_API_TOKEN` | 可选 API 鉴权令牌（设置后所有受保护 REST/日志/指标/SSE 接口强制校验；支持 `CV_SERVER_API_TOKEN` 别名） | `""`（不启用） |
| `CV_ENABLE_DEMOS` | 是否软加载独立 `demos/` 全场景示例包（设 `false` 可一键关闭全部 Demo 驱动、规则与自动播种） | `true` |
| `CV_LOCALE` | 后端默认语言（`zh-CN` / `en-US`） | `zh-CN` |
| `CV_STORAGE_DB_PATH` | SQLite 数据库路径 | `data/cv_stream.db` |
| `CV_LOG_ROOT_DIR` | 三层日志根目录 | `logs` |
| `BACKEND_PORT` / `WEB_PORT` | Compose 宿主机映射端口 | `8000` / `5173` |
| `APP_UID` / `APP_GID` | Docker 构建时后端非 root 用户 UID/GID（匹配宿主机挂载目录权限） | `1000` / `1000` |

### 生产安全检查清单

1. **启用接口鉴权**：通过 `CV_API_TOKEN` 注入强随机密钥（切勿使用默认空串暴露在公网或不可信局域网）。REST 请求使用 `X-API-Key` 或 `Authorization: Bearer <token>`。
2. **收窄 CORS 与 MediaMTX 源白名单**：
   - 在 `backend/config/settings.yaml` 将 `server.cors_origins` 从 `["*"]` 改为实际前端域名。
   - 在 `infra/mediamtx/mediamtx.yml` 开启 `authInternalUsers` 并限制 `webrtcAllowOrigins`（9997 管理端口默认仅绑定 `127.0.0.1`）。
3. **HTTPS 部署建议**：Nginx 已内置 `/api/`、`/api/logs/biz/stream`（长连接关闭缓冲）与 `/whep/`（含 `Location` 头重写）反代路径；挂接 HTTPS 反向代理时只需将 `CV_MEDIAMTX_WEBRTC_PUBLIC_BASE` 设为 `https://<域名>/whep` 即可避免浏览器混合内容拦截。

### 监控与排障接口

- **存活探针**：`GET /api/health`（公开只读，检测 SQLite `SELECT 1`、后台日志写线程存活与活跃管线数）。
- **Prometheus 指标**：`GET /api/metrics`（输出符合 Prometheus 0.0.4 规范的流状态、采样/推流 FPS、重连数、算法错误计数与日志丢弃数）。
- **三层日志目录结构**：
  - `backend/logs/biz/YYYY-MM-DD.log` & `.jsonl`：现场运维人话业务日志（默认保留 15 天）。
  - `backend/logs/dev/app.log`、`error.log`、`modules/*.log`：开发轮转日志（自动 gzip 压缩）。
  - `backend/logs/ai/YYYY-MM-DD.jsonl` & `incidents/*.json`：系统发生真实故障（`error_code` / `exception` / `is_system_fault=True`）时自动生成几 KB 的完整上下文快照包，可直接交给 AI 分析根因。

---

## 7. 工程门禁与高频 FAQ

### 本地全栈校验命令

```bash
make check          # 一键运行全部检查（后端 + 前端 + 基础设施）
make check-backend  # ruff check + ruff format --check + pyright + pytest (145项)
make check-frontend # biome check + tsc --noEmit + vitest run (27项) + vite build
make check-infra    # docker compose config + .githooks 语法检查
make format         # 一键格式化前后端代码
```

### 高频问题排查

- **Q1：局域网其他电脑打开页面看不到视频画面（一直转圈 `connecting`）？**
  - 启动 Docker 时务必传入宿主机真实局域网 IP：`PUBLIC_HOST=192.168.x.x docker compose up -d`。并确保防火墙放行 TCP `8889`（WHEP 信令）与 UDP `8189`（WebRTC 媒体流）。
- **Q2：Linux Docker 挂载 `./backend/data` 和 `./backend/logs` 启动报 `PermissionError`？**
  - 构建镜像时传入宿主机当前用户 UID/GID：`docker compose build --build-arg APP_UID=$(id -u) --build-arg APP_GID=$(id -g)`，或确保宿主机对应目录归属 `1000:1000`。
- **Q3：为什么 `docker compose --profile mock up` 时容器内拉不到默认 `settings.yaml` 里的 `127.0.0.1` 流？**
  - `backend/src/cv_stream_base/config.py` 在检测到 `CV_MEDIAMTX_RTSP_PUBLISH_BASE=rtsp://mediamtx:8554` 时会自动把默认 `rtsp://127.0.0.1:8554/...` 改写为容器内网关地址 `rtsp://mediamtx:8554/...`。若首次已生成了旧的 `backend/data/cv_stream.db`，请删除或通过 UI 更新流地址即可。
- **Q4：Linux 服务器画面叠加中文标签显示方块（豆腐块）？**
  - 请在宿主机或容器镜像中安装中文字体（如 `fonts-noto-cjk` 或 `fonts-wqy-zenhei`），`FrameRenderer` 会自动探测并加载，不要依赖无 CJK 字形的西文字体。
