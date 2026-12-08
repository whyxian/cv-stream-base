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
4. **依赖声明约束**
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

1. **状态变更原子性与回滚**：
   - `PipelineManager` 涉及配置/管线变更的方法必须持有 `self._lock`（`threading.RLock`），热更新失败必须自动回滚旧配置与旧管线。
2. **引用完整性与模式兼容性守卫**：
   - 删除/禁用仍被摄像头绑定的推理服务，或将服务驱动 `output_mode`（`json` ↔ `image`）修改为与已绑定规则冲突的模式时，必须返回 `400` 并给出本地化错误说明。
3. **守护线程异常兜底**：
   - 拉流/推流/算法后台线程内允许捕获 `Exception` 防止单帧异常打死线程，但必须记录脱敏日志或更新错误状态，严禁静默吞掉核心逻辑错误。

---

## 4. 国际化（i18n）与测试要求

1. **三段式 Key 规范**：严格遵循 `<layer>.<domain>.<id>`（`api.*`、`log.*`），`zh-CN.json` 与 `en-US.json` 的键集合与 `{param}` 占位符必须 100% 同步（由 `tests/test_i18n.py` 强制校验）。
2. **业务日志双轨制**：L1 业务日志优先传入 `message_key` + `message_params`，保证前端切换语言时历史/实时日志即时重译。
3. **本地校验命令**：
   ```bash
   cd backend
   .venv/bin/ruff check src tests
   .venv/bin/ruff format --check src tests
   .venv/bin/pyright
   .venv/bin/pytest -v
   ```
