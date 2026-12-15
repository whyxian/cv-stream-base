# 后端编码规范（Python / FastAPI）

> 面向 `backend/src/cv_stream_base` 与 `backend/tests`。配套文档：[中文代码注释规范](./code-commenting-spec.md)、[三级日志规范](./three-tier-logging-spec.md)。

---

## 1. 分层与依赖边界

1. **纯配置模型收口在 `config.py`**
   - `StreamItemConfig`、`InferenceServiceConfig`、`RuleBindingConfig`、`MultiStreamRuleConfig` 等纯 Pydantic 配置模型统一定义在 `cv_stream_base/config.py`，避免 `rules/`、`inference/`、`core/pipeline/` 之间产生循环导入。
2. **推理客户端 vs 后处理规则严格解耦**
   - `inference/` 必须保持**无状态**（仅负责单帧协议编解码与 HTTP/Mock 调用），禁止在推理客户端里写跨帧状态机或直接发业务告警。
   - `rules/` 负责**有状态时序防抖与跨摄像头联动**（`SlidingWindowCounter`、`StreamRule`、`RuleCoordinator`）。
3. **推理服务一等实体与零重启热切换**
   - 物理算法节点按 `service_id` 独立注册在 `InferenceServiceRegistry`，**不做跨节点自动故障转移**（保障健康 GPU 节点的实时性）。
   - 摄像头管线通过 `ManagedInferenceProxy` 间接持有服务客户端，更新服务端点/参数时热替换底层实例，不重启 RTSP/FFmpeg。
4. **驱动级展示字典内聚与图层化渲染**
   - 算法类别/状态的多语言映射（`DISPLAY_MAP: dict[str, DisplaySpec]`）属于算法与后端的工程契约，必须就近定义在 `inference/` 驱动旁，**禁止**暴露到 SQLite 配置表、PUT API 或前端配置表单。
   - `ManagedInferenceProxy` 在推理返回后统一调用 `apply_display_map()` 填充 `Detection.display_label` / `display_state` / `color`；规则按原始 `label` 匹配、按 `display_label` 生成告警。
   - `FrameRenderer` 采用无状态 `OverlayLayer` 协议组合绘制（默认 `BBoxLayer` + `HudLayer`），新增视觉叠加层（ROI、热力图等）应实现独立 Layer 并注入，禁止把业务绘制逻辑耦合进单一大函数。
5. **语音播报规则生成与回放剥离**
   - 客户端语音播报载荷（`VoicePayload`）统一由 `rules/` 在 `AlgoAlert.voice` 中生成，复用既有 SSE 业务日志通道下发；历史回放（`replay`）与日期查询必须剥离 `voice` 字段（详见 [语音播报与后端 TTS 扩展指南](./voice-announcement.md)）。
6. **依赖声明约束**
   - 无头容器统一使用 `opencv-python-headless`，禁止引入带 GUI 依赖的 `opencv-python`。

---

## 2. 类型标注与静态检查纪律

1. **统一启用延迟注解**：所有模块首行必须包含 `from __future__ import annotations`。
2. **Pydantic v2 Schema 多语言元信息**：
   - 使用 `cv_stream_base.core.i18n.i18n_field_extra(title_key, description_key)` 构造 `Field(json_schema_extra=...)`，禁止直接手写字面量字典（避免 `dict` 不变性触发 Pyright / PyCharm 重载告警）。
3. **多线程与 `Optional` 局部非空收窄**：
   - 启动线程统一使用局部引用：`thread = threading.Thread(...); self._thread = thread; thread.start()`。
   - 访问可能被 `stop()` 并发置空的 `self._proc` / `self._proc.stdin` 前，必须先绑定局部变量并判空（`proc = self._proc`），既满足 Pyright 静态收窄又消除多线程 TOCTOU 竞态。
4. **链式比较与简洁语法**：优先使用 `0 < a <= b` 等 Pythonic 链式比较；所有代码必须通过 `ruff check`、`ruff format --check` 与 `pyright`。

---

## 3. 并发安全、热更新与容错

1. **双锁分层与原子性回滚**：
   - `PipelineManager` 使用 `self._op_lock` 串行化启停/增删改/批量导入操作，使用 `self._lock`（`threading.RLock`）仅保护内存字典与配置快照；**严禁**在持有 `self._lock` 期间调用 `pipeline.stop()` / `thread.join()`，避免阻塞只读查询或引发死锁。
   - 推理服务与跨流规则更新必须先落盘验证，若 `configure()` 或 DB 写入失败须回滚至上一个已校验快照。
2. **鉴权与安全边界**：
   - REST 接口统一使用 `verify_api_token`（仅认 `X-API-Key` / `Authorization: Bearer`），仅 SSE 长连接使用 `verify_api_token_sse` 放行 `?token=`（详见 [API 与状态机规范](./api-and-fsm-spec.md)）。
   - `InferenceServiceRegistry.acquire_runtime()` 必须在释放 `_lock` 与 `entry.lock` 之后再 `yield`，严禁持锁 `yield`。
3. **引用完整性与模式兼容性守卫**：
   - 删除/禁用仍被摄像头绑定的推理服务，或将服务驱动 `output_mode`（`json` ↔ `image`）修改为与已绑定单流/跨流规则冲突的模式时，必须返回 `400` 并给出本地化错误说明。
4. **守护线程异常兜底**：
   - 拉流/推流/算法后台线程内允许捕获 `Exception` 防止单帧异常打死线程，但必须记录脱敏日志（`sanitize_url` / `sanitize_text`）或更新错误状态，严禁静默吞掉核心逻辑错误。

---

## 4. 国际化（i18n）与测试要求

1. **三段式 Key 规范**：严格遵循 `<layer>.<domain>.<id>`（`api.*`、`log.*`），`zh-CN.json` 与 `en-US.json` 的键集合与 `{param}` 占位符必须 100% 同步（由 `tests/test_i18n.py` 强制校验）。
2. **业务日志双轨制**：L1 业务日志优先传入 `message_key` + `message_params`，保证前端切换语言时历史/实时日志即时重译。
3. **测试 Fixture 复用**：新增后端测试优先复用 `backend/tests/conftest.py` 中的共享工厂函数（如 `make_logging_config`、`make_hub`、`make_frame_packet`、`make_snapshot`），避免重复构造配置样板。
4. **本地校验命令**：
   ```bash
   cd backend
   .venv/bin/ruff check src tests
   .venv/bin/ruff format --check src tests
   .venv/bin/pyright
   .venv/bin/pytest -v
   ```
