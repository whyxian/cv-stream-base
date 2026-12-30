# 语音播报架构与后端 TTS 扩展指南

本文档记录 `cv-stream-base` 跨端语音播报模块的当前实现架构，以及未来接入**后端统一 TTS 音频接口**或**现场预录音频**的标准扩展方案。

---

## 1. 当前架构与契约

1. **规则驱动（Single Source of Truth）**
   - 语音播报指令由规则引擎（`backend/src/cv_stream_base/rules/`）在触发 `AlgoAlert` 时附带 `VoicePayload` 生成，包含 `text`、`text_key`、`text_params`、`priority`（`normal` / `urgent`）、`interrupt`、`dedup_key`、`cooldown_sec` 与预留字段 `audio_url`。
   - 每个内置规则均提供 `voice_enabled` 参数开关（默认开启）。
2. **复用实时 SSE 通道**
   - 语音载荷随 `BizLogEntry.voice` 通过既有 `GET /api/logs/biz/stream` 下发，不引入额外连接。
   - 历史回放（`replay`）与日期查询接口会自动剥离 `voice` 字段，防止刷新页面或断线重连时批量重播旧告警。
3. **跨端兼容降级链（`frontend/src/voice/`）**
   - 前端按优先级依次尝试：
     1. **`AudioUrlProvider`**（当 `voice.audio_url` 非空时优先播放服务端音频流）
     2. **`WebSpeechProvider`**（浏览器 / Electron 标准 Web Speech API）
     3. **`ElectronNativeTtsProvider`**（Electron 主进程 IPC 调用系统原生语音：macOS `say` / Windows `System.Speech` / Linux `espeak-ng`）
     4. **`BeepFallbackProvider`**（Web Audio API 蜂鸣兜底，保证无语音包环境仍有声音提示）
4. **规则级静音与三档播报范围**
   - 播放器角标小喇叭按**后处理规则实例**独立静音（单流 `single:<stream_id>:<rule>` / 跨流 `multi:<rule_id>` 跨参与画面共享联动），图标呈三态（全开 / 部分静音 / 全部静音或全局关闭）。
   - 顶栏全局语音设置支持 3 档播报范围：**全站全部**（`all`）/ **仅上墙画面**（`visible`）/ **仅当前焦点**（`focus`）；跨流联合规则按 `related_stream_ids` 匹配范围。

---

## 2. 未来扩展：后端 TTS 音频接口方案

当现场需要**统一音色**、**无语音包的极简终端/大屏**、或**高拟真神经网络语音**时，无需重构现有协议和前端播放器，直接利用已预留的 `VoicePayload.audio_url` 即可接入。

### 2.1 推荐架构：懒加载 URL + 哈希磁盘缓存

> **核心原则**：绝不在 `StreamPipeline` 推理主循环或 `rules/` 内部同步调用 TTS，避免阻塞视频帧处理与推流实时性。

```text
Rule 产生 VoicePayload(text / text_key / text_params)
  └─> LogHub / routes_logs 仅拼接懒加载 URL（零耗时）：
        audio_url = "/api/tts/speak?text=...&lang=zh-CN"
  └─> SSE 推送给全部客户端
  └─> 客户端 AudioUrlProvider 发起 GET /api/tts/speak
        ├─ 命中本地缓存 data/tts_cache/{sha256}.wav -> 毫秒级直接返回 FileResponse
        └─ 未命中 -> 按 hash 单飞锁防并发穿透 -> 调 TTS 引擎合成并落盘 -> 返回音频流
```

**优势**：
- **不拖慢帧率**：推理线程只拼 URL 字符串，合成完全由 HTTP 请求异步触发。
- **多端零重复合成**：监控室多台大屏/客户端同时收到告警，仅首次请求触发合成，其余直接命中缓存。
- **高频告警近乎零延迟**：如“1号通道未佩戴安全帽”首次合成后长期命中磁盘缓存。

### 2.2 三种后端引擎选型对比

| 方案 | 适用场景 | 推荐实现 | 特点 |
| :--- | :--- | :--- | :--- |
| **方案 A：独立 TTS 容器微服务（推荐）** | 追求拟人音色、已有 GPU/算力节点 | 单独部署 `CosyVoice` / `Fish-Speech` / `Kokoro` 容器，`cv-backend` 仅做 HTTP 代理 + 本地缓存 | 与推理服务池解耦思路一致，不污染 `cv-backend` 镜像体积与依赖 |
| **方案 B：内嵌离线 CPU 引擎** | 纯内网离线工控机、无 GPU、少容器部署 | 集成 `sherpa-onnx`（VITS / Matcha 中文模型）或 `piper-tts` | 纯 CPU 约 100~300ms 出声，完全离线无外网依赖 |
| **方案 C：静态预录音频文件** | 告警文案固定、只需几条真人/专业配音 | FastAPI `StaticFiles` 挂载 `/api/tts/static/`，规则直接下发 `/api/tts/static/no_helmet.wav` | 零算力、零延迟、实现最简单 |

### 2.3 音频体积与缓存容量参考

按典型工业告警播报长度（约 10~15 个字，时长 **2~4 秒**，单声道人声）估算：

| 格式 | 推荐参数 | 每秒体积 | 3 秒告警大小 | 缓存 1000 条占用 |
| :--- | :--- | :--- | :--- | :--- |
| **WAV（语音标准）** | 16 kHz / 16-bit / 单声道 | ~32 KB/s | **~96 KB** | ~96 MB |
| **WAV（神经网络 TTS 常用）** | 24 kHz / 16-bit / 单声道 | ~48 KB/s | **~144 KB** | ~144 MB |
| **MP3（人声推荐）** | 48~64 kbps / 单声道 | 6~8 KB/s | **18~24 KB** | ~20 MB |
| **Opus / OGG** | 24~32 kbps / 单声道 | 3~4 KB/s | **9~12 KB** | ~10 MB |

- **局域网部署**：优先直接返回 16kHz/24kHz 单声道 WAV，省去转码耗时，单条 100~150 KB 传输仅 1~2ms。
- **公网/低带宽部署**：转码为 64 kbps MP3，单条约 20 KB 且全平台浏览器与 Electron 原生支持。

---

## 3. 未来落地改造清单

确定引擎选型后，按以下 4 步即可平滑接入：

1. **后端新增 `backend/src/cv_stream_base/core/tts/`**
   - 定义 `TtsEngine` 协议（`async def synthesize(text: str, lang: str) -> bytes`）。
   - 实现 `TtsCache`：`sha256(f"{lang}:{voice}:{text}")` 落盘 `data/tts_cache/`，配套按 hash 的 `asyncio.Lock`（单飞锁）与容量上限 LRU 清理。
2. **后端新增 `backend/src/cv_stream_base/api/routes_tts.py`**
   - 提供 `GET /api/tts/speak?text=...&lang=zh-CN`（或静态目录 `/api/tts/static/{filename}`）。
   - 限制 `text` 最大长度（如 `<= 200` 字符），响应头设置 `Cache-Control: public, max-age=86400`。
3. **统一注入 `audio_url`（保持规则层零侵入）**
   - 新增全局配置项 `TTS_SERVER_ENABLED`（默认 `false`）。
   - 开启时在 `routes_logs.py` 或 `LogHub` 下发 SSE 前自动填充 `voice.audio_url`；关闭时保持 `None`，客户端自动走本地 TTS 降级链。
4. **前端补齐跨端绝对 URL 解析（兼容 Electron）**
   - Web 端同源访问相对路径 `/api/tts/speak?...` 即可播放；
   - Electron 桌面端以 `file://` 加载页面，需在 `useVoiceStore.ts` 或 `AudioUrlProvider` 中用当前 `apiBase` 执行 `new URL(audioUrl, apiBase).toString()` 补全后端 origin。
