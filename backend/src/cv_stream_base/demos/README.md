# 新能源动力电池包智能产线 · 9 路全域视觉监控 Demo

本目录（`backend/src/cv_stream_base/demos/`）为完全独立、可一键移除的 9 路全场景参考实现包。
通过环境变量 `CV_ENABLE_DEMOS=false` 或直接删除本目录即可零残留交付正式业务项目。

## 9 路全景监控矩阵（填满 9 宫格，覆盖 7 大工位）

| 路号 | 工位 | 推理服务（`driver`） | 挂载规则 | 核心展示能力 |
| :--- | :--- | :--- | :--- | :--- |
| `cam_01` | `PACK_S1_INFEED` | `pack_ppe_guard`（`json`） | `consecutive_alert` + `pack_zone_crossing` | ROI 电子围栏多边形、连续帧防抖、多帧轨迹越线 |
| `cam_02` | `PACK_S1_INFEED` | `cell_laser_weld`（`image`） | `defect_flag` | `image` 标注图直出模式、与 `cam_01` 组成同工位双视角告警与 FSM |
| `cam_03` | `PACK_S2_TORQUE` | `module_assembly_sop`（`json`） | `action_sequence` | 5 步线性 SOP 状态机（含停滞超时拦截） |
| `cam_04` | `PACK_S3_EOL` | `eol_vision_gate`（`json`） | `qc_branch_flow` | 分支 DAG 状态机（直通/返工回退/不良剔除） |
| `cam_05` | `PACK_S4_HV_BAY` | `pack_ppe_guard`（`json`） | `pack_temporal_vlm_verify` | **【2.0】单流攒 3 帧异步提交 VLM 二次复核** |
| `cam_06` | `PACK_S5_STEREO` | `pack_ppe_guard`（`json`） | `consecutive_alert` | **【2.0】双目左视角，与 `cam_07` 异步联合 VLM 复核** |
| `cam_07` | `PACK_S5_STEREO` | `pack_ppe_guard`（`json`） | `consecutive_alert` | **【2.0】双目右视角，可现场演示三态小喇叭跨画面联动静音** |
| `cam_08` | `PACK_S6_AGV` | `pack_ppe_guard`（`json`） | `pack_zone_crossing` | 多路共享连接池 + AGV 通道多帧轨迹越线 |
| `cam_09` | `PACK_S7_OUTBOUND` | `eol_vision_gate`（`json`） | 接入整线接力 FSM | 跨工位整线 5 路串联接力终点（`cam_01→02→03→04→09`） |

## 4 条跨摄像头联合规则

- `s1_co_alert`（`multi_cam_co_alert`）：`cam_01 + cam_02` 同步协同告警
- `s1_dual_fsm`（`pack_station_dual_fsm`）：`cam_01 + cam_02` 同工位双视角质检状态机（`D1→D2→D_OK/D_HOLD`）
- `s5_dual_vlm_verify`（`pack_dual_view_vlm_verify`）：`cam_06 + cam_07` 同期帧异步批量 VLM 联合复核（`requires_frame=True`）
- `pack_line_relay`（`pack_line_relay_fsm`）：`cam_01→cam_02→cam_03→cam_04→cam_09` 混合模式整线接力状态机

## 启动命令

```bash
docker compose --profile mock up -d --build
```
