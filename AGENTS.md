# AGENTS.md — CV Stream Base 工程协作指南

本仓库为工业视觉流监控基座（FastAPI + PyAV + FFmpeg/MediaMTX + React 19 + Electron + SQLite）。
所有人类开发者与 AI 编程助手在修改代码前，**必须**遵守以下规范文档与门禁命令。

## 必读规范索引

- **项目定位与边界声明（Non-Goals）**：[docs/project-positioning.md](./docs/project-positioning.md)
- **后端编码规范**：[docs/backend-coding-spec.md](./docs/backend-coding-spec.md)
- **前端编码规范**：[docs/frontend-coding-spec.md](./docs/frontend-coding-spec.md)
- **前端视觉设计系统（Palantir Gotham）**：[docs/FRONTEND-DESIGN.md](./docs/FRONTEND-DESIGN.md)
- **中文代码注释规范**：[docs/code-commenting-spec.md](./docs/code-commenting-spec.md)
- **三级日志架构规范**：[docs/three-tier-logging-spec.md](./docs/three-tier-logging-spec.md)
- **语音播报与后端 TTS 扩展指南**：[docs/voice-announcement.md](./docs/voice-announcement.md)
- **视频流管线架构与扩展指南**：[docs/video-pipeline-spec.md](./docs/video-pipeline-spec.md)
- **算法客户端与后处理规则扩展规范**：[docs/inference-and-rules-spec.md](./docs/inference-and-rules-spec.md)
- **API 契约与状态机（FSM）扩展规范**：[docs/api-and-fsm-spec.md](./docs/api-and-fsm-spec.md)

## 核心架构不变量

1. **三一等实体**：推理服务（`inference_services`）、摄像头（`streams`）、跨摄像头联动规则（`multi_stream_rules`）各自独立持久化于 SQLite。
2. **物理算力严格隔离**：不做跨 GPU 节点自动故障转移；多套同类算法以独立 `service_id` 注册，摄像头通过 `ManagedInferenceProxy` 实现零重启热切换。
3. **三层模式兼容契约**：驱动 `output_mode`（`json` / `image`）与规则 `supported_modes` 在后端元信息、前端过滤提示、后端保存校验三层强制对齐。
4. **中英双语同步**：前后端均采用三段式 Key（`ui.*` / `api.*` / `log.*`），`zh-CN` 与 `en-US` 键集合及占位符必须完全一致。
5. **驱动字典内聚、图层化渲染与规则驱动语音**：类别/状态展示字典（`DISPLAY_MAP`）仅定义在后端 `inference/` 驱动内，不开放前端配置；画面叠加走无状态 `OverlayLayer` 组合；语音播报由后端 `rules/` 生成并经实时 SSE 下发（历史 `replay` 必须剥离）。

## 提交前统一门禁（纯本地离线）

> **AI 助手必查项**：在新机器/公司内网环境首次参与开发或准备 `git commit` 前，先检查 `git config core.hooksPath` 是否为 `.githooks`；若未配置，必须主动执行或提示用户执行 `make install-hooks` 开启本地离线自动门禁。

首次克隆仓库后执行一次启用本地 Git Hook 自动拦截（`pre-commit` 按目录增量静态检查，`pre-push` 全栈检查）：

```bash
make install-hooks
```

日常手动执行全栈校验（`check-backend` + `check-frontend` + `check-infra`）：

```bash
make check
```

分端命令：
- 后端：`make check-backend`（`ruff check` 含 `S` 安全与 `C90` 复杂度/`PERF` + `ruff format --check` + `pyright` 覆盖 `src` 与 `tests` + `pytest`）
- 前端：`make check-frontend`（`biome check src electron` 含认知复杂度限制 + `node --check` 校验 Electron 脚本 + `tsc --noEmit` + `pnpm test` / `vitest` + `vite build`）
- 基础设施：`make check-infra`（`docker compose config` + `.githooks` 语法检查；`pre-commit` 另含 >5MB 大文件/产物拦截与明文私钥/RTSP 凭据防误提交守卫）
- 自动格式化：`make format`
