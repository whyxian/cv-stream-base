# cv-stream-base（视觉流基座）

面向工业视觉项目（YOLO 动作识别、表面缺陷检测、工序状态机等）的**可复用全栈脚手架模板**，开箱即用提供：

> **项目定位**：面向工厂受控内网 / 单台边缘工控机（1~16 路）的轻量级工业视觉流**二次开发基座**（非多租户公网 SaaS，非商业 NVR 成品）。详见 **[项目定位与边界声明（Non-Goals）](docs/project-positioning.md)**。

- **RTSP 稳定拉流与预处理（`RtspStream`）**：PyAV 按需降帧解码、4 种长宽比变换、单槽丢旧保新背压与指数退避重连。
- **FFmpeg + MediaMTX 低延迟推流（`VideoPublisher`）**：硬件编码器自动探测（NVENC / QSV / VideoToolbox / libx264）、断帧保活与 WebRTC WHEP（~300ms）多终端观看。
- **推理服务池与双模式渲染（`inference/` + `FrameRenderer`）**：物理服务一等实体热切换、`json` / `image` 双模式、`DISPLAY_MAP` 驱动级多语言翻译与无状态 `OverlayLayer` 图层组合。
- **规则引擎、状态机与跨端语音（`rules/` + `voice/`）**：单流/跨摄像头联动防抖、交互式 FSM（含单工位多机位与跨工位联合状态机）、SSE 实时下发及 `AudioUrl → Web Speech → Electron 原生 TTS → Beep` 四级语音播报。
- **工位合规统计与每工位班次（`routes_stats.py` + `StatsWorkspace`）**：规则级 `compliant`/`non_compliant` 自动打标、支持跨午夜的多班次快照、趋势图、右侧挤压式明细下钻、抓拍取证预览与 CSV 导出。
- **三层日志与全栈国际化（`LogHub` + `i18n`）**：现场人话日志（SSE + 历史回溯）、开发 gzip 轮转日志与 AI 故障快照（`incidents/`），前后端中英双语键 100% 同步校验。
- **Electron + React 战术控制台 & 可删全场景 Demo**：Palantir 暗色三栏配置工作台、`demos/` 独立可拔插参考包（4 路全场景 + 14 天历史统计自动播种，支持一键关闭或整目录删除）与 `cv-mock-rtsp` 断流注入测试工具。

---

## 30 秒快速体验

```bash
# 一键启动全栈服务 + 4 路全场景 Mock RTSP 测试流（局域网部署将 127.0.0.1 替换为服务器 IP）
PUBLIC_HOST=127.0.0.1 docker compose --profile mock up -d --build
```

启动后打开 Web 控制台 `http://127.0.0.1:5173`（后端 Swagger 文档 `http://127.0.0.1:8000/docs`）。后续正式开发可按 [demos/README.md](backend/src/cv_stream_base/demos/README.md) 两步关闭或删除全部示例。

---

## 文档导航

| 文档 | 内容说明 |
|---|---|
| **[项目定位与边界](docs/project-positioning.md)** | 目标运行画像（1~16 路单机内网）、In-Scope 能力边界与 Non-Goals 评审准则 |
| **[功能全景清单](docs/features.md)** | 6 大核心模块功能汇总（视频管线、推理服务池、规则/FSM/语音、日志/API、控制台、部署门禁） |
| **[使用指南](docs/usage-guide.md)** | 本地热重载启动、Electron 打包、Mock 演练、控制台操作、算法接入、环境变量与 FAQ |
| **[视频流管线架构](docs/video-pipeline-spec.md)** | 全链路并发模型、PyAV/FFmpeg 调优、ROI 中文渲染、WHEP 零重连与短视频扩展蓝图 |
| **[API 与状态机规范](docs/api-and-fsm-spec.md)** | REST 权限矩阵、SSE 三类事件协议与工作流状态机（FSM）前后端扩展契约 |
| **[三层日志规范](docs/three-tier-logging-spec.md)** | L1 业务 / L2 开发 / L3 AI 诊断日志架构、脱敏机制与跨项目迁移模板 |
| **[语音播报指南](docs/voice-announcement.md)** | 四级降级语音引擎、优先级队列与后端统一 TTS 接口扩展 |
| **[编码与协作规范](AGENTS.md)** | [后端规范](docs/backend-coding-spec.md) · [前端规范](docs/frontend-coding-spec.md) · [视觉设计](docs/FRONTEND-DESIGN.md) · [注释规范](docs/code-commenting-spec.md) |

---

## 目录结构

```text
cv-stream-base/
├── AGENTS.md                       # AI 与团队工程协作总入口（规范索引 + 本地门禁）
├── Makefile                        # 一键全栈校验（make check）与本地 Hook 安装
├── .githooks/                      # 纯离线 pre-commit / pre-push 自动代码门禁
├── docker-compose.yml              # MediaMTX + 后端 + Nginx 前端 + 可选 Mock RTSP
├── mock_videos/                    # 放入现场测试视频，自动转成 RTSP 流
├── infra/                          # 后端/前端/Mock Dockerfile、Nginx 与 MediaMTX 配置
├── docs/                           # 使用指南、架构专题与工程规范文档
├── backend/                        # Python (uv + FastAPI + PyAV + OpenCV + SQLite)
│   ├── config/settings.yaml        # 默认基础配置、推流参数与三层日志开关
│   ├── src/cv_stream_base/
│   │   ├── core/                   # ingest / publish / pipeline / logging / storage / i18n
│   │   ├── inference/              # 【扩展区】无状态推理驱动、DISPLAY_MAP 与服务池热切换
│   │   ├── rules/                  # 【扩展区】单流防抖规则、状态机与跨摄像头联动协调器
│   │   ├── mock_rtsp/              # 视频转 RTSP + 合成流 + 断流注入 CLI
│   │   └── api/                    # REST CRUD + SSE 实时日志与状态机推送
│   └── tests/
└── frontend/                       # Electron + Vite + React 19 + TypeScript + Tailwind + Zustand
    ├── electron/                   # Electron 主进程 & preload（含原生 TTS 与 WHEP 桥接）
    └── src/
        ├── i18n/                   # 前端强类型中英双语词典
        ├── voice/                  # 跨端语音播报队列与 4 级降级驱动
        ├── sdk/                    # 统一 REST 客户端与 WebRTC WHEP 播放器
        ├── stores/                 # 流状态 / SSE 业务日志 / 状态机 / 语音 Store
        └── components/             # 监控大屏、三栏配置工作台、状态机图与通用浮层组件
```

---

## 本地离线门禁

```bash
make install-hooks  # 首次克隆启用 pre-commit / pre-push 自动拦截
make check          # 全栈校验（后端 ruff + pyright + pytest，前端 biome + tsc + vitest + build，基础设施）
make format         # 一键全栈自动格式化
```
