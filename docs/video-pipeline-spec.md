# 视频流管线架构与编解码 / 渲染 / WebRTC 扩展指南

> **文档定位**：本规范系统沉淀 `cv-stream-base` 从**摄像头 RTSP 拉流 → 降帧预处理 → 双模式推理渲染 → FFmpeg 稳态推流 → MediaMTX 分发 → 前端 WebRTC 零重连播放**的全链路工程架构、低延迟调优参数、背压与容错设计，以及面向工业现场的扩展蓝图与跨项目迁移清单。
> 配套文档：[使用指南](./usage-guide.md) · [三层日志规范](./three-tier-logging-spec.md) · [语音播报架构](./voice-announcement.md)

---

## 目录

1. [全链路数据流与线程 / 进程模型](#1-全链路数据流与线程--进程模型)
2. [拉流与预处理架构（`RtspStream` + `transforms`）](#2-拉流与预处理架构rtspstream--transforms)
3. [双模式管线与图层化渲染（`StreamPipeline` + `FrameRenderer`）](#3-双模式管线与图层化渲染streampipeline--framerenderer)
4. [稳态推流与硬件编码调优（`VideoPublisher` + FFmpeg）](#4-稳态推流与硬件编码调优videopublisher--ffmpeg)
5. [流媒体分发与前端零重连播放（MediaMTX + WHEP + `StreamWall`）](#5-流媒体分发与前端零重连播放mediamtx--whep--streamwall)
6. [未来视频能力扩展蓝图与跨项目迁移清单](#6-未来视频能力扩展蓝图与跨项目迁移清单)

---

## 1. 全链路数据流与线程 / 进程模型

为了在“高帧率摄像头（25/30 FPS）+ 波动推理耗时（20~500 ms）+ 多路并发观看”下保证**低延迟、不积压、不断流**，单路视频流在后端采用 **“三阶段解耦 + 单槽丢旧保新”** 并发模型（每路 4 个守护线程 + 1 个独立的 FFmpeg 编码子进程）：

```mermaid
flowchart LR
    subgraph Ingest["Stage 1: 拉流解码 (rtsp-ingest 线程)"]
        AV["PyAV (FFmpeg libavformat)"] -->|"仅命中 target_fps 时转 BGR + transform"| Slot1["单槽 Condition 缓冲 (丢旧保新)"]
    end

    subgraph Pipe["Stage 2: 推理与渲染 (pipeline 线程)"]
        Slot1 -->|"get_latest_frame(only_new=True)"| Inf["ManagedInferenceProxy (json / image)"]
        Inf -->|"AlgoResult"| Rule["单流规则 + RuleCoordinator"]
        Inf -->|"AlgoResult"| Render["FrameRenderer (OverlayLayer 组合)"]
        Render -->|"packet.image.copy()"| Slot2["单槽推流缓冲 (latest_seq)"]
    end

    subgraph Pub["Stage 3: 推流输出 (ffmpeg-push + ffmpeg-stderr + FFmpeg 子进程)"]
        Slot2 -->|"单调时钟定频 + 保活占位帧"| PipeIn["stdin (_write_all 循环写)"]
        PipeIn --> FF["FFmpeg 子进程 (-bf 0 / RTSP TCP)"]
        FF -->|"stderr 日志尾部"| Err["ffmpeg-stderr 线程"]
    end

    FF -->|"RTSP 推流 :8554"| MTX["MediaMTX 网关"]
    MTX -->|"WebRTC WHEP :8889 (~300ms)"| Web["Browser / Electron (WhepSession + StreamWall)"]
    MTX -->|"HLS :8888"| HLS["HLS 兼容回放"]
```

### 端到端延迟预算分解（典型 12 FPS / 720p 内网场景）

| 环节 | 典型耗时 | 关键保障机制 |
|---|---:|---|
| RTSP 网络拉流 + 解码 | 40 ~ 120 ms | `fflags=nobuffer`、`flags=low_delay`、`thread_type="SLICE"`（禁帧级多线程缓冲） |
| 推理 + 规则 + 渲染 | 20 ~ 150 ms | 单槽 `only_new=True` 不消费积压旧帧；ROI 局部 PIL 中文绘制 |
| FFmpeg 编码 + RTSP 推流 | 30 ~ 80 ms | `bufsize=0` 无用户态缓存、全零 B 帧（`-bf 0`）、`-preset ultrafast/veryfast` + `zerolatency` |
| MediaMTX + WebRTC WHEP | 80 ~ 150 ms | 局域网 1.5s ICE 收集超时、UDP 8189 媒体直传 |
| **端到端总延迟** | **~200 ~ 450 ms** | 任意环节临时抖动均通过丢旧帧自愈，绝不累积雪崩延迟 |

---

## 2. 拉流与预处理架构（`RtspStream` + `transforms`）

实现位于 [rtsp_stream.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/ingest/rtsp_stream.py) 与 [transforms.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/ingest/transforms.py)。

### 1) PyAV 低延迟参数与网络防卡死

- **关键 demuxer 选项**：
  - `fflags="nobuffer"`、`flags="low_delay"`、`reorder_queue_size="0"`：关闭输入缓冲与重排队列。
  - `rtsp_transport="tcp"`（或 `"udp"`）：工控机内网默认强制走 TCP，避免 UDP 丢包花屏；支持 `rtsp://` 与 `rtsps://` 两种协议头。
  - `timeout=<timeout_us>`：适配 FFmpeg 5+ / PyAV 19（已废弃旧版 `stimeout`），将读取超时以微秒注入 demuxer，并在 `av.open(..., timeout=(read_timeout_sec, read_timeout_sec))` 同时限制建连与读帧超时。
- **关键解码器选项**：
  - `video_stream.thread_type = "SLICE"`：严禁使用 `"AUTO"`（会触发 `FF_THREAD_FRAME` 缓存 4~16 帧引入数百毫秒延迟），仅允许片内多线程。

### 2) 按需降帧解码与单调累加器

工业摄像头常输出 25/30 FPS，而算法往往只需 10~15 FPS：
1. `rtsp-ingest` 线程持续从 `container.demux(video_stream)` 排空包，防止 libav 内部缓冲堆积。
2. 仅在距上次采样达到目标间隔时才执行 `frame.to_ndarray(format="bgr24")` 与 `transform_frame()`，其余帧仅解码丢弃（不浪费 CPU 做 `YUV -> BGR` 与缩放）。
3. **单调目标锚点累加器**：使用 `next_emit_mono += min_interval` 步进（漂移超过 2 倍间隔时重对齐），消除朴素 `last_emit_mono = now_mono` 在 25→12 FPS 场景下的量化丢帧漂移（避免 12 FPS 实际掉成 8.33 FPS）。

### 3) 单槽背压、坏帧容错与安全停机

- **多消费者游标支持**：`get_latest_frame(only_new=True, last_frame_id=...)` 支持独立调用方传入游标互不干扰，并在唤醒后立即检查 `_stop_event.is_set()`。
- **单坏帧不拆流**：遇到偶发 `av.error.InvalidDataError` 仅跳过当前帧，连续失败达阈值后才关闭容器走指数退避重连；重连退避指数上限钳位（`min(attempt - 1, 30)`），防止 7×24 长期断流后 `2 ** 1024` 抛出 `OverflowError`。
- **代数令牌防僵尸线程**：每次 `start()` 生成递增 `(run_gen, stop_event)`；即使旧 `av.open()` 卡在 C 层超过 `stop()` 等待时间，旧线程苏醒后也无法覆盖新状态或误标 `STOPPED`。

### 4) 图像长宽比变换（`transforms.py`）

支持四种模式，且统一保留 `(H, W, 1)` 单通道三维形状：
- `keep`：等比缩放到不超过目标框的最小边界（不填充黑边）。
- `stretch`：直接拉伸至 `(target_w, target_h)`。
- `letterbox`：等比缩放后居中补黑边（支持灰度 2D、BGR 3 通道、BGRA 4 通道）。
- `center_crop`：等比放大覆盖目标框后居中裁剪。

---

## 3. 双模式管线与图层化渲染（`StreamPipeline` + `FrameRenderer`）

实现位于 [runner.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/pipeline/runner.py) 与 [renderer.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/pipeline/renderer.py)。

### 1) 双模式处理与异常隔离

- **`json` 模式**：推理返回结构化 `Detection`（`bbox`、`label`、`state`、`score`、`is_alert`）与 `alerts`；经 `ManagedInferenceProxy` 注入 `DISPLAY_MAP` 多语言展示字段后，由规则引擎防抖并交 `FrameRenderer` 绘制。
- **`image` 模式**：推理返回已标注图像 `rendered_image`，`FrameRenderer` 直接在此图上叠加可选 `HudLayer` / 自定义图层后推流。
- **阶段级异常隔离**：推理阶段异常按 `ALGO_TIMEOUT` / `ALGO_HTTP_ERROR` / `ALGO_INVALID_RESPONSE` 分类上报；单条规则评估与单条告警派发各自独立 `try/except`，一条规则出错绝不阻断其余规则与 `RuleCoordinator` 状态同步；即使摄像头断流无帧，管线循环仍定时上报心跳。

### 2) 无状态 `OverlayLayer` 与逐标签紧致 ROI 绘制

`FrameRenderer` 通过实现 `OverlayLayer` 协议的无状态图层按顺序组合绘制：

```python
from typing import Protocol
import numpy as np
from cv_stream_base.core.pipeline.models import AlgoResult, FramePacket

class RoiZoneLayer:
    """示例自定义图层：在画面上叠加固定检测区域电子围栏。"""

    def __init__(self, polygon: list[tuple[int, int]]) -> None:
        self._pts = np.array(polygon, dtype=np.int32)

    def draw(
        self,
        canvas: np.ndarray,
        packet: FramePacket,
        result: AlgoResult,
        *,
        locale: str | None = None,
    ) -> None:
        import cv2
        cv2.polylines(canvas, [self._pts], isClosed=True, color=(0, 215, 255), thickness=2)
```

> [!IMPORTANT]
> **为什么采用“逐标签紧致 ROI + 分层即时绘制”？**
> OpenCV `cv2.putText` 不支持中文，但全帧 `BGR -> RGB -> PIL -> RGB -> BGR` 每帧拷贝可达 25 MB/帧（1080p）；而把 `HudLayer` 和 `BBoxLayer` 合并成一个大并集 ROI 又会退化成 95% 全帧转换且破坏图层 Z-order。
> 因此 `renderer.py` 在**每个图层内部**仅裁剪单条中文标签的最小外接矩形做 PIL 绘制并立即写回，同时处理多行 `\n` 高度计算（`multiline_textbbox`）、BGRA Alpha 置 255、非 `uint8` 图像兼容以及极小画面（`h < 5`）边界钳位，既保 Z-order 又把拷贝开销降到几个 KB。

---

## 4. 稳态推流与硬件编码调优（`VideoPublisher` + FFmpeg）

实现位于 [video_publisher.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/publish/video_publisher.py)。

### 1) 非阻塞单槽推流与保活机制

- 算法线程调用 `publisher.push(frame)` 仅做通道/类型校验（兼容灰度/BGRA 转 BGR、强制 `uint8`、尺寸对齐偶数）并覆盖单槽 `_latest_frame`，耗时亚毫秒级，绝不阻塞推理。
- `ffmpeg-push` 后台线程按单调时钟定频消费：有新帧推新帧；无新帧时在 `keepalive_enabled=True` 下重发上一帧或生成带提示文案的深色占位帧，保证 MediaMTX 与前端 WebRTC 不断流。

### 2) 管道 I/O 与安全停机红线

1. **`bufsize=0` 必须配 `_write_all` 循环写**：无缓冲 `io.FileIO.write()` 单次系统调用可能发生短写（未能一次写完 2.76 MB 的 720p `bgr24` 帧），必须循环推进 `memoryview` 直到全量写入完成，否则 FFmpeg `rawvideo` 帧边界会永久错位花屏。
2. **停机先杀子进程再关 `stdin`**：若 MediaMTX 卡死导致 `stdin.write()` 阻塞，必须先 `terminate()` / `kill()` 并 `wait()` 回收 FFmpeg 进程，让写线程通过 `EPIPE`/`BrokenPipeError` 退出后再关闭 FD，严禁跨线程先关正在写入的 `stdin`。
3. **RTSP 输出超时**：FFmpeg `-f rtsp` 输出侧使用 `-timeout 5000000`（微秒，已对本仓库 FFmpeg 二进制实测生效；`-rw_timeout` 在部分 RTSP muxer 上会被静默忽略）。

### 3) 硬件编码器自动探测与 WebRTC 无 B 帧矩阵

`detect_best_h264_encoder()` 按优先级枚举，并通过 `lavfi` 1 帧冒烟测试（且单候选超时不中断其余探测、瞬态错误不污染缓存）：

| 编码器 | 适用平台 | 关键低延迟参数 | 说明 |
|---|---|---|---|
| `h264_nvenc` | NVIDIA GPU | `-preset p1 -tune ll -zerolatency 1 -bf 0` | 工业服务器首选硬编 |
| `h264_qsv` | Intel 核显 / 工控机 | `-preset veryfast -bf 0` | 低功耗边缘盒子常用 |
| `h264_videotoolbox` | macOS Apple Silicon / Intel | `-realtime true -bf 0` | Mac 本地开发调优 |
| `libx264` | 通用 CPU 兜底 | `-preset ultrafast -tune zerolatency -bf 0` | 基于 `imageio-ffmpeg` 零依赖回退 |

> [!CAUTION]
> **所有编码器必须强制 `-bf 0`（零 B 帧）**：WebRTC（WHEP）基于实时 RTP 传输，存在 B 帧会导致解码顺序与显示顺序错乱，浏览器端出现明显画面抖动、回跳或几百毫秒额外缓冲。

---

## 5. 流媒体分发与前端零重连播放（MediaMTX + WHEP + `StreamWall`）

### 1) MediaMTX 网关与网络穿透配置

配置位于 [mediamtx.yml](file:///Users/whyxian/Developer/cv-stream-base/infra/mediamtx/mediamtx.yml)、[docker-compose.yml](file:///Users/whyxian/Developer/cv-stream-base/docker-compose.yml) 与 [nginx.conf](file:///Users/whyxian/Developer/cv-stream-base/infra/frontend/nginx.conf)：

- **局域网跨机 WebRTC ICE**：Docker 桥接模式下，MediaMTX 默认仅采集容器内网 IP，导致局域网其他机器无法连通 ICE。`docker-compose.yml` 通过 `MTX_WEBRTCADDITIONALHOSTS=${PUBLIC_HOST:-127.0.0.1}` 注入宿主机真实 IP，并映射 `8889/tcp`（WHEP 信令）与 `8189/udp`（媒体传输）。
- **HTTPS 同源反代（`/whep/`）**：Nginx 内置 `location /whep/` 转发至 `http://mediamtx:8889/`，并配置 `proxy_redirect / /whep/;` 改写 MediaMTX 返回的 `201 Created` `Location` 头，确保后续 trickle-ICE `PATCH` 与 `DELETE` 释放请求在 HTTPS 下不触犯混合内容拦截。

### 2) 前端 `WhepSession` 与 `StreamWall` 零重连

实现位于 [whepClient.ts](file:///Users/whyxian/Developer/cv-stream-base/frontend/src/sdk/whepClient.ts)、[useWhepPlayer.ts](file:///Users/whyxian/Developer/cv-stream-base/frontend/src/sdk/useWhepPlayer.ts) 与 [StreamWall.tsx](file:///Users/whyxian/Developer/cv-stream-base/frontend/src/components/StreamWall.tsx)：

1. **音视频分流兼容**：无论 SDP 是否携带 `a=msid` 或音视频分属不同 `MediaStream`，`ontrack` 均将轨道合并进同一 `deliveredStream`（不会后到的音频把视频 `srcObject` 冲成黑屏）。
2. **断连防抖与退避重置**：`connectionState === "disconnected"` 设 3 秒宽限期，恢复 `connected` 后立刻重置重连退避次数 `attempt = 0`。
3. **资源严格回收**：监听 `pagehide` 触发 `keepalive: true` 的 `DELETE` 请求清理服务端 MediaMTX 会话；Electron 桌面端由主进程 `whep:post`/`whep:delete`（带 `senderFrame` 校验、Link-Local/IPv6 SSRF 防护与 `redirect: "error"`）代发规避局部环境拦截。
4. **零重连布局动画**：`StreamWall` 使用稳定槽位 `key` + `useLayoutEffect` FLIP 动画实现 `1+5` 主画面切换；双击全屏放大时通过 CSS `hidden` 隐藏其余槽位而非卸载组件，退出放大无需任何 WebRTC 重协商。

---

## 6. 未来视频能力扩展蓝图与跨项目迁移清单

### 1) 告警前后 N 秒短视频切片（事件取证扩展蓝图）

当前架构已预留 `events.image_path` 与 `detail_json` 字段（[database.py](file:///Users/whyxian/Developer/cv-stream-base/backend/src/cv_stream_base/core/storage/database.py)），若新项目需要“告警自动保存前后 5 秒 MP4 取证片段”，建议按以下方式无侵入扩展：

1. **环形编码/帧缓冲（`ClipRecorder`）**：在 `StreamPipeline` 内维护一个 `collections.deque(maxlen=pre_sec * fps)` 轻量帧环（或复用 H.264 编码后 GOP 缓存，内存占用更低）。
2. **异步切片落盘**：收到规则 `AlgoAlert` 时，截取前 `N` 秒缓冲并继续收集后 `M` 秒帧，投递给独立线程池用 FFmpeg/PyAV 封装为 `clips/YYYY-MM-DD/<stream_id>_<event_id>.mp4`，路径回填至 `record_event(..., image_path=clip_path)`。
3. **保留期联动清理**：复用 `LogHub.cleanup_expired_logs()` 的按天目录清理策略同步清理过期 MP4，防止工控机爆盘。

### 2) 主 / 子码流分离与硬件解码（高路数扩展）

- **子码流预览 + 主码流推理**：当单机接入 16+ 路 4K 摄像头时，可让 `StreamItemConfig` 增加 `preview_rtsp_url`（子码流 720p 直接喂前端预览），主码流仅按 2~5 FPS 解码送高精度缺陷检测模型，可减少约 60% 编解码 CPU 开销。
- **硬件解码（NVDEC / QSV）**：在 `RtspStream` 的 `av.open(..., options=...)` 旁扩展 `hwaccel` 选项或独立 `NvdecRtspStream`（保持 `get_latest_frame() -> FramePacket` 契约不变即可无缝替换）。

### 3) 跨项目迁移检查清单

将本脚手架的视频管线迁移到新业务项目时，请逐项核对：

- [ ] **保持三阶段单槽解耦**：切勿把算法推理放进 `RtspStream` 解码线程，也切勿在推理线程直接同步等待 FFmpeg 管道写入。
- [ ] **保持帧率与分辨率配比**：确认 `RtspStream.target_fps` 与 `VideoPublisher.publish_fps` 匹配现场网络带宽与算法吞吐。
- [ ] **核对无 B 帧配置**：新增自定义硬件编码器分支时务必保留 `-bf 0`，避免 WebRTC 播放异常。
- [ ] **核对容器网络与字体**：Docker 跨机部署设置 `PUBLIC_HOST`，Linux 镜像内确认已安装 CJK 字体（如 `fonts-noto-cjk`）。
