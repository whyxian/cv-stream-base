# 中文代码注释规范（开发与 AI 协作通用版）

> **文档定位**：本规范提炼自 `cv-stream-base` 的全栈工程实践，面向**团队日常研发、Code Review 与 AI 编程助手协作**。规范跨语言适用，重点覆盖 **Python** 与 **TypeScript / React**，可直接复用或复制到任意新项目的 `docs/` 与 `AGENTS.md` 中落地执行。

---

## 一、核心原则

好的代码应当**靠命名与结构说明“做了什么（What）”**，好的注释则负责补全代码本身无法表达的**“为什么这么做（Why）”、“关键步骤边界”与“隐含不变量（Invariants）”**。

### 四条基本铁律

1. **写 Why，不写 What**：如果把代码翻译成中文就能得到这句话，这句注释就应该删掉。注释只解释**意图、业务约束、权衡取舍与异常兜底**。
2. **先结构化，再标骨架**：超过 20 行或包含多个阶段（校验 → 变更 → 落盘 → 回滚）的核心流程，用**分步编号注释**划清阶段边界，让阅读者 3 秒扫出主干逻辑。
3. **注释与代码同生共死**：修改逻辑时必须同步更新对应注释；**撒谎的注释比没有注释危害更大**。
4. **中文为主，术语保留英文原词**：叙述使用简洁准确的中文，专有名词、协议、API 与代码标识符保持英文原样（如 `RTSP`、`WebRTC`、`FLIP`、`RLock`、`Pydantic`），避免生硬直译。

---

## 二、分步编号规范（核心流程骨架法）

当一个函数或副作用块承担**多阶段核心流程**（通常 ≥ 2 个逻辑阶段，或包含前置校验、外部 I/O、状态切换、兜底/回滚）时，统一使用**阿拉伯数字 + 右括号**标注阶段骨架：

- Python：`# 1) ...`、`# 2) ...`、`# 3) ...`（子步骤可用 `# 2.1) ...`）
- TypeScript / JavaScript：`// 1) ...`、`// 2) ...`、`// 3) ...`（子步骤可用 `// 2.1) ...`）

### 编写要点

- **一条编号概括一个完整逻辑块**（通常覆盖 5~25 行代码），不要每 1~2 行就编一个号。
- **把“目的/边界/兜底动作”写进编号句**，而不是只写动词名（例如写 `# 4) 热更新失败自动回滚：恢复旧配置，若旧管线原先在运行则尝试重新拉起`，而不是 `# 4) 异常处理`）。
- **步骤编号前后保持适当空行**，形成视觉分段。

### 2.1 项目真实好例子

#### 示例 A：多阶段热更新 + 异常自动回滚（Python）

摘自 `backend/src/cv_stream_base/core/pipeline/manager.py`（`PipelineManager.upsert_stream`）：

```python
def upsert_stream(self, item: StreamItemConfig) -> dict[str, Any]:
    """
    新增或热更新单路摄像头全量配置（支持失败自动回滚与密码保留）。
    """
    with self._lock:
        # 1) 快照旧配置与运行态，供后续热启动或写库失败时回滚
        old_cfg = self._configs.get(item.stream_id)
        was_running = (
            item.stream_id in self._pipelines and self._pipelines[item.stream_id].is_running()
        )

        # 2) 还原未改动的脱敏密码（***），并对适配器参数执行 Pydantic 强校验
        resolved_url = _preserve_masked_password(item.rtsp_url, old_cfg.rtsp_url if old_cfg else None)
        candidate = self._validate_adapter_params(item.model_copy(update={"rtsp_url": resolved_url}))

        # 3) 停止并移除旧管线，按新配置热启动并持久化到 SQLite
        if item.stream_id in self._pipelines:
            self.stop_stream(item.stream_id)
            self._pipelines.pop(item.stream_id, None)

        try:
            self._configs[candidate.stream_id] = candidate
            if candidate.enabled:
                self.add_and_start(candidate)
            if self._db is not None:
                self._db.upsert_stream(candidate)
        except Exception:
            # 4) 热更新失败自动回滚：恢复旧配置，若旧管线原先在运行则尝试重新拉起
            if old_cfg is not None:
                self._configs[old_cfg.stream_id] = old_cfg
                if old_cfg.enabled and was_running:
                    with contextlib.suppress(Exception):
                        self.add_and_start(old_cfg)
            else:
                self._configs.pop(candidate.stream_id, None)
            raise

        # 5) 记录业务审计日志并返回最新摘要
        ...
```

> **亮点**：5 条编号完整勾勒出“快照 → 校验 → 切换 → 回滚 → 审计”的事务边界，哪怕未来接手者不逐行读实现，也能一眼确认回滚不变量。

#### 示例 B：嵌套循环 + 懒加载节流（Python）

摘自 `backend/src/cv_stream_base/core/ingest/rtsp_stream.py`（`RtspStream._run_loop`）：

```python
# 1) 外层重连循环：维护 CONNECTING / RECONNECTING 状态并按指数退避恢复断连
while not self._stop_event.is_set():
    ...
    try:
        # 2) 打开 PyAV 容器、定位视频轨并启用多线程解码，连接成功后重置重试计数
        container = av.open(...)
        ...

        # 3) 内层全速解码循环：持续排空解码器缓冲防延迟积压，每秒更新一次滑动窗口 FPS
        for frame in container.decode(video_stream):
            ...
            # 4) 懒加载 YUV->BGR 节流：未命中目标 FPS 窗口时直接跳过昂贵的色彩转换与缩放
            if last_emit_mono > 0 and (now_mono - last_emit_mono) < min_interval:
                continue

            # 5) 命中窗口后执行 BGR 转换与分辨率变换，写入单槽缓冲唤醒下游消费端
            bgr = frame.to_ndarray(format="bgr24")
            ...
    except Exception as exc:
        # 6) 异常归类与指数退避重连：超出最大重试次数进入 ERROR 态，否则可中断等待
        ...
```

> **亮点**：外层重连与内层解码容易看晕，编号把关键性能优化意图（为何“全速解包但按窗口转 BGR”）交代得一清二楚。

#### 示例 C：复杂浏览器渲染机制（TypeScript / React）

摘自 `frontend/src/components/StreamWall.tsx`（FLIP 动画）：

```tsx
// 2) FLIP 四步平滑动画（First -> Last -> Invert -> Play）：
//    切布局、1+5 切焦点或双击放大/还原时，仅通过 CSS transform 过渡位移和缩放，
//    全程不卸载重建各槽位内的 StreamPlayer，从而避免 WebRTC 断流与重新协商。
useLayoutEffect(() => {
  ...
  cellRefs.current.forEach((el, idx) => {
    // 2.1) Last：DOM 已按新网格布局完成，读取目标位置尺寸并计算与旧位置的位移/缩放差值
    const next = el.getBoundingClientRect();
    ...

    // 2.2) Invert：先禁用过渡，用 transform 将元素瞬间“拉回”切换前的位置和大小，并抬高焦点格层级
    el.style.transformOrigin = "top left";
    el.style.transition = "none";
    el.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${sx}, ${sy})`;
    ...

    // 强制浏览器同步回流（reflow），确保 Invert 起始帧在开启 transition 前落地
    void el.offsetWidth;

    // 2.3) Play：下一帧开启缓动过渡并将 transform 归零，由浏览器平滑过渡到目标网格位置
    const rafId = window.requestAnimationFrame(() => {
      el.style.transition = "transform 360ms cubic-bezier(0.22, 1, 0.36, 1)";
      el.style.transform = "translate3d(0, 0, 0) scale(1, 1)";
    });
    ...
  });
}, [heroSlot, layout, maximizedSlot]);
```

> **亮点**：不仅用 `2.1)` / `2.2)` / `2.3)` 拆清 FLIP 阶段，还特别注释了看似“多余”的 `void el.offsetWidth;` 防止后人误删导致动画失效。

### 2.2 正反对比（好 vs 坏）

#### Python 对比

```python
# ❌ 坏：逐行复述代码，噪声极高，看不出业务意图
# 获取锁
with self._lock:
    # 获取旧配置
    old_cfg = self._configs.get(item.stream_id)
    # 判断是否在运行
    was_running = item.stream_id in self._pipelines and self._pipelines[item.stream_id].is_running()
    # 调用保留密码函数
    resolved_url = _preserve_masked_password(item.rtsp_url, old_cfg.rtsp_url if old_cfg else None)
```

```python
# ✅ 好：按阶段归并，说明“为什么存快照、为什么还原密码”
with self._lock:
    # 1) 快照旧配置与运行态，供后续热启动或写库失败时回滚
    old_cfg = self._configs.get(item.stream_id)
    was_running = (
        item.stream_id in self._pipelines and self._pipelines[item.stream_id].is_running()
    )

    # 2) 还原未改动的脱敏密码（***），并对适配器参数执行 Pydantic 强校验
    resolved_url = _preserve_masked_password(item.rtsp_url, old_cfg.rtsp_url if old_cfg else None)
    candidate = self._validate_adapter_params(item.model_copy(update={"rtsp_url": resolved_url}))
```

#### TypeScript / React 对比

```tsx
// ❌ 坏：解释语法本身，忽略关键防坑原因
// 设置 closed 为 true
this.closed = true;
// 如果 pc 存在就关闭
if (this.pc) {
  this.pc.ontrack = null;
  this.pc.onconnectionstatechange = null;
  this.pc.close();
  this.pc = null;
}
```

```tsx
// ✅ 好：说明清理顺序与防异步回调污染的不变量
// 1) 标记已关闭并解绑事件回调，防止异步回调在会话销毁后污染上层状态
this.closed = true;
if (this.pc) {
  this.pc.ontrack = null;
  this.pc.onconnectionstatechange = null;
  this.pc.close();
  this.pc = null;
}
```

---

## 三、四类必写注释场景 vs 四类禁写注释场景

### 3.1 四类必写注释场景

凡是出现以下四类代码，**必须**写清楚原因或约束，否则在 Code Review 中应要求补充：

| 类别 | 关注点（必须交代清楚的内容） | 本项目真实范例 |
|---|---|---|
| **1. 并发与线程同步** | 锁保护的范围与顺序、条件变量唤醒前提、防止虚假唤醒/竞态的二次校验、跨线程队列背压策略 | `rtsp_stream.py` `get_latest_frame`：`# 3) 二次校验帧号并推进消费游标，防止超时唤醒或停止信号导致返回旧帧` |
| **2. 状态机与生命周期** | 状态流转前提、销毁/重置时的反注册顺序、为什么必须加兜底定时器或幂等守卫 | `whepClient.ts` `close()`：先解绑 `ontrack` / `onconnectionstatechange` 再 `close()`，随后发 `DELETE` 释放服务端会话；`StreamWall.tsx`：`transitionend` + `420ms` 兜底定时器防样式残留 |
| **3. 防坑与兼容性兜底** | 平台差异（macOS/Windows/Linux）、外部协议限制、第三方库/编解码器硬约束、看似“怪异”的 workaround 触发条件 | `electron/main.cjs` & `whepClient.ts`：Electron `file://` 渲染进程直发请求携带 `Sec-Fetch-Site: cross-site` 触发 MediaMTX 403，改由主进程 IPC 代发；`video_publisher.py`：`# H.264 编码要求宽高均为偶数`；`detect_best_h264_encoder`：1 帧空输出冒烟测试防容器无 GPU 驱动假阳性 |
| **4. 性能与资源管理** | 懒加载跳过昂贵计算的时机、对象/文件句柄复用与释放时机、缓存失效策略、防内存泄漏手段 | `rtsp_stream.py`：未命中目标 FPS 窗口时跳过 `YUV->BGR` 转换；`hub.py` `_get_daily_handle`：`buffering=1` 行缓冲复用当天句柄；`hub.py` `_capture_caller_location`：`finally: del frame` 防止 Python 栈帧循环引用导致内存泄漏 |

### 3.2 四类禁写注释场景

1. **复述代码字面意思的废话注释**
   - 反例：`count += 1  # 计数器加 1`、`return result  // 返回结果`、`if user is None:  # 如果用户为空`。
   - 原则：如果代码逻辑过于晦涩以至于需要逐行翻译，应优先**提炼具名变量或拆分子函数**，而不是堆砌注释。
2. **过时或与代码矛盾的“撒谎注释”**
   - 反例：注释写“重试 3 次，每次间隔 5 秒”，实际代码已改为指数退避且 `max_retries=-1`。
   - 原则：改逻辑必同步改注释；无法确认历史注释是否仍成立时，先核实代码再修正或删除。
3. **大段被注释掉的废弃代码（僵尸代码）**
   - 反例：文件里留着几十行 `# old_logic(...)` 或 `/* 之前方案 ... */`。
   - 原则：Git 已经完整保存了历史版本，直接删除；确需保留迁移说明时，用 1 句自然语言注释说明设计变更即可。
4. **流水账式的修改日记、署名与无主 TODO**
   - 反例：`# 2026-03-12 zhangsan fix bug`、`// TODO: 以后优化`。
   - 原则：变更历史由 `git blame` / PR 记录承载。若确需留 `TODO` / `FIXME`，必须写清**具体条件与动作**，例如：`# TODO(perf): 路数超过 16 路时将单写线程拆分为按层异步写入`。

---

## 四、Docstring & JSDoc 模板规范

### 4.1 Python Docstring 规范

- 遵循 PEP 257，使用中文三双引号 `"""..."""`。
- **与 Type Hints 分工**：类型已经由类型注解（如 `timeout: float | None = 1.0 -> FramePacket | None`）完整表达，**不要在 Docstring 里重复写一遍冗余的 `:type:` / `:rtype:`**，只补充语义、边界行为、副作用与关键异常。
- **简单函数用单行**；**对外核心类、复杂协议/配置入口用多行**。

```python
# 1) 单行 Docstring：工具函数 / 内部辅助方法
def _preserve_masked_password(incoming_url: str, existing_url: str | None) -> str:
    """前端编辑流配置时若未修改脱敏密码（仍为 ***），自动保留原 RTSP 密码。"""


# 2) 多行 Docstring：对外公开的核心方法（说明关键参数语义与不变量）
def get_latest_frame(
    self,
    *,
    timeout: float | None = 1.0,
    only_new: bool = True,
) -> FramePacket | None:
    """
    获取当前最新一帧（FramePacket）。

    当 `only_new=True` 时，最多等待 `timeout` 秒以获取比上次更新的新帧，
    避免算法端对同一帧画面重复推理；超时或流已停止时返回 `None`。
    """


# 3) 类 Docstring：一句话定位 + 核心职责要点（适合门面类/管理器/中枢类）
class LogHub:
    """
    三层日志中枢：
      - 第一层（Biz 现场业务日志）：中文人话日志、按天落盘、去重防刷屏与 SSE 实时推流。
      - 第二层（Dev 开发者日志）：标准滚动日志，支持 app / error / modules 独立开关。
      - 第三层（AI 诊断日志）：高信噪比 NDJSON 事件流与自动生成的 Incident 故障快照包。
    """
```

- **类内方法分区**：当类较长（> 150 行）时，用统一格式的区块分隔注释划分职责：
  ```python
  # ---- 链式配置方法 ----
  # ---- 生命周期控制 ----
  # ---- 后台拉流与解码主循环 ----
  ```

### 4.2 TypeScript / React JSDoc 规范

- 对外导出的**组件、自定义 Hook、核心类与关键工具函数**使用标准 `/** ... */` JSDoc（IDE 悬停即可直接看到中文说明）。
- 与 TypeScript 类型系统分工：**不重复写 `@param {string}` 类型**，只在 Props 字段语义不自明或有特殊约定（单位、默认值、互斥关系）时添加行内 JSDoc。

```tsx
export interface StreamPlayerProps {
  streamId: string | null;
  /** 为 true 时在顶部渲染流切换下拉框，适合单画面独立使用场景 */
  showSelector?: boolean;
  /** 叠加在视频画面之上的自定义业务浮层（如告警统计、ROI 开关） */
  overlay?: ReactNode;
}

/**
 * 轻量级 MediaMTX WebRTC WHEP 播放会话封装。
 * Electron（Chromium）及现代浏览器原生支持，零插件即可实现低延迟播放。
 */
export class WhepSession { ... }

/**
 * 等待 ICE 候选收集完成，超过 timeoutMs 后直接放行。
 * 局域网场景下首批 host 候选通常已足够建连，超时兜底可避免首帧起播被无效网卡拖慢。
 */
private waitForIceGathering(pc: RTCPeerConnection, timeoutMs: number): Promise<void> { ... }
```

- **JSX 区域注释**：在复杂页面/组件模板中，仅在**大的布局区块边界**加简短 `{/* ... */}`（如 `{/* 视频墙顶部工具栏 */}`、`{/* 多画面网格区域 */}`），不要给每个按钮或 `<div>` 写注释。

### 4.3 排版与风格细节

- 注释符号后保留 1 个空格：`# 说明`、`// 说明`。
- 中文与英文/数字之间保留 1 个半角空格（如 `按 12 FPS 节流`、`避免触发 MediaMTX 403 拦截`）。
- 优先使用**块上方独立行注释**，尽量少写行尾注释；行尾注释仅用于枚举值、常量或简短配置项说明（如 `keep | stretch | letterbox | center_crop`）。
- 单行注释尽量控制在 100 字符以内；超过时换行并保持缩进对齐。

---

## 五、代码评审速查表与 AI 协作提示词模板

### 5.1 Code Review 注释 5 项速查表

在合并 PR 或完成核心模块开发前，对照以下 5 项快速自查：

- [ ] **无废话复述**：是否删掉了所有翻译代码字面意思的低价值注释？
- [ ] **主干清晰**：核心多步骤流程（状态切换、热更新、重连、复杂渲染）是否使用了 `# 1)` / `// 1)` 分步编号标清阶段与回滚边界？
- [ ] **四类必写已覆盖**：并发锁/条件变量、生命周期清理、平台/协议防坑（如 403 / 偶数宽高 / 冒烟测试）、性能优化意图是否都写明了“为什么”？
- [ ] **零僵尸与零撒谎**：是否有大段被注释掉的旧代码，或与最新实现不一致的过期注释？
- [ ] **契约完整**：对外导出的类、组件、Hook、关键函数是否配有简洁准确的中文 Docstring / JSDoc？

### 5.2 AI 协作提示词模板（可直接复制到 `AGENTS.md`）

将以下片段直接复制到新项目的 `AGENTS.md`（或 `.cursorrules` / 系统提示词）中，即可让 AI 编程助手在生成和重构代码时自动遵守本规范：

```markdown
## 中文代码注释规范（强制遵守）

1. **只写 Why 与关键不变量，严禁复述代码**：
   - 不要写“获取锁”“变量加 1”“返回结果”等翻译代码字面意思的废话注释。
   - 注释使用简洁中文，专业术语与标识符保留英文原词（中英文/数字间加空格）。

2. **多步骤核心流程使用分步编号注释**：
   - 在包含多阶段逻辑、状态流转、外部 I/O 或异常回滚的核心函数中，使用 `# 1) ...`（Python）或 `// 1) ...`（TS/JS）划分阶段骨架，嵌套子步骤用 `2.1)`。
   - 每条编号概括该阶段的**目的、约束或兜底动作**，覆盖一个完整逻辑块而非逐行编号。

3. **以下四类场景必须写清原因注释**：
   - 并发与线程同步（锁保护范围、条件变量二次校验、背压/丢帧策略）；
   - 状态机与生命周期（销毁解绑顺序、防异步回调脏写、兜底定时器）；
   - 防坑与兼容性兜底（平台差异、协议/编解码器硬约束、看似怪异的 workaround）；
   - 性能与资源管理（懒加载跳过条件、句柄/连接复用、防内存泄漏与防重排）。

4. **Docstring & JSDoc 约定**：
   - 对外导出的类、组件、Hook、核心方法需提供简洁中文 Docstring（Python）或 JSDoc（TS/React）；
   - 不与 Type Hints / TypeScript 类型重复写类型声明，只补充语义、边界与副作用。

5. **清理纪律**：
   - 修改代码时同步更新受影响的注释；严禁保留大段被注释掉的废弃代码或无上下文的 `TODO`。
```
