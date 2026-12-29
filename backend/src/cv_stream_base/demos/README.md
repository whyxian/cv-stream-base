# `demos/` — 全场景可拔插参考示例包

本目录集中存放 `cv-stream-base` 的**全部场景参考 Demo**，通过 `create_app()` 的公开扩展点（`extra_inference_specs` / `extra_overlay_layers`）无侵入注入框架内核，**零耦合、可一键关闭或整目录删除**。

## 场景索引（1 场景 1 示例）

| 工位 (`station_id`) | 摄像头 / 规则 | 驱动 / 模式 | 展示与参考要点 |
| :--- | :--- | :--- | :--- |
| **`station_A`**（两班倒，含跨午夜） | `cam_01`（主视角） | `demo_safety_fence`（`json`） | `DISPLAY_MAP` 中英字典、`BBoxLayer` + `PolygonLayer` 围栏红/绿切色、`consecutive_alert` 防抖、`demo_roi_trajectory` 多帧历史轨迹越线与置信度平滑、语音播报、告警抓拍 |
| **`station_A`**（同工位 2 机位） | `cam_02`（侧视角） | `demo_surface_defect`（`image`） | 标注图直出（`rendered_image` + `has_defect`）、`defect_flag` 冷却告警、告警抓拍 |
| ↳ **同工位多机位联合** | `co_alert_01`（`cam_01` + `cam_02`） | `multi_cam_co_alert`（`json + image`） | 同工位双视角时间窗协同判定；且两路流在「数据统计」自动聚合到同一个 `station_A` |
| **`station_B`**（三班倒） | `cam_03`（SOP 装配） | `demo_sop_action`（`json`） | 真实检出信号驱动线性 SOP 状态机（`A→B→C→D→E`），周期性停滞触发超时 `non_compliant`，正常闭环记 `compliant` |
| **`station_C`**（继承 `_default` 全天） | `cam_04`（质检分流） | `demo_qc_inspect`（`json`） | 配合 `qc_branch_flow` 展示带分支与返工回退弧线的 DAG 状态机流程图与实时统计 |
| ↳ **同工位双视角状态机** | `station_a_dual_fsm`（`cam_01` + `cam_02`） | `demo_station_dual_cam_fsm`（`multi`） | 单工位多机位多场景示例：与 `co_alert_01` 并存，独立驱动 `D1→D2→D_OK/D_HOLD` |
| ↳ **四路全串联跨工位状态机** | `line_relay_01`（`cam_01` → `cam_02` → `cam_03` → `cam_04`） | `demo_line_relay_fsm`（`multi`） | `json + image` 混合四路串联 DAG（`S1→S2→S3→S4→DONE/F1`），画面底部 `1/N` 与右侧面板均可切换 |
| **自定义叠加层** | — | `DemoWatermarkLayer` | 无状态 `OverlayLayer` 协议参考，按 `result.extra["demo_badge"]` 绘制角标 |
| **外部 HTTP 服务** | — | `http_server_example.py` | `http_json` 与 `http_image`（含 `X-CV-*` 响应头）最小可运行参考 |
| **历史统计播种** | — | `seed_data.py` | 首次启动自动播种 3 套班次与近 14 天历史统计数据（所有模拟行带 `detail.demo_seed = true`） |

## 两步彻底删除所有 Demo（零残留）

### 方式一：仅通过环境变量临时关闭（保留代码作为参考）

```bash
export CV_ENABLE_DEMOS=false
```

### 方式二：从项目彻底删除

1. **删除本目录**（及可选隔离测试文件）：
   ```bash
   rm -rf backend/src/cv_stream_base/demos
   rm -f backend/tests/test_demos_isolation.py
   ```
2. **替换配置**：将 `backend/config/settings.yaml` 中的 `inference_services`、`streams`、`multi_stream_rules` 替换为你自己的现场相机与算法服务地址。

> 无需修改任何框架内核代码（`main.py` 通过 `try/except ImportError` 软加载），删除后所有核心服务与内核单测仍可正常启动与通过。

## 清理已播种的模拟历史统计数据

```sql
DELETE FROM events WHERE detail_json LIKE '%"demo_seed": true%';
```
