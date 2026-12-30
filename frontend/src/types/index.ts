import type { VoicePayload } from "../voice";

/** 视频流生命周期状态（与后端 Pipeline 状态机保持一致） */
export type StreamState = "IDLE" | "CONNECTING" | "RUNNING" | "RECONNECTING" | "ERROR" | "STOPPED";

/** 后端 MediaMTX 暴露的多协议播放地址集合（前端默认优先使用 webrtc_whep） */
export interface PlayUrls {
  webrtc_whep?: string;
  webrtc_page?: string;
  hls?: string;
  rtsp?: string;
}

/** 单路视频流已启用的单流后处理规则摘要（用于前端按规则控制语音静音） */
export interface ActiveRuleSummary {
  rule: string;
  voice_enabled: boolean;
}

/** 单路视频流运行态摘要（由 /api/streams 轮询返回，用于列表、电视墙与指标展示） */
export interface StreamSummary {
  stream_id: string;
  station_id?: string;
  name: string;
  rtsp_url?: string;
  enabled?: boolean;
  inference_service_id: string;
  inference_service_name?: string;
  rules_count?: number;
  active_rules?: ActiveRuleSummary[];
  state: StreamState;
  running: boolean;
  target_fps: number;
  src_fps: number;
  out_fps: number;
  avg_algo_ms: number;
  processed_frames: number;
  play_urls: PlayUrls;
}

/** RTSP 拉流断线重连的指数退避参数 */
export interface ReconnectConfig {
  max_retries: number;
  base_delay_sec: number;
  max_delay_sec: number;
  backoff_factor: number;
}

/** 单路视频流上挂载的后处理规则配置 */
export interface RuleBindingConfig {
  rule: string;
  enabled: boolean;
  params: Record<string, unknown>;
}

/** 跨摄像头联合判定规则配置（挂载在全局 RuleCoordinator 上） */
export interface MultiStreamRuleConfig {
  rule_id: string;
  name: string;
  rule: string;
  stream_ids: string[];
  enabled: boolean;
  params: Record<string, unknown>;
}

/** 独立推理服务实例配置（1 个服务 = 1 个确定端点与共享连接池） */
export interface InferenceServiceConfig {
  service_id: string;
  name: string;
  driver: string;
  enabled: boolean;
  params: Record<string, unknown>;
  output_mode?: "json" | "image";
}

/** 推流编码器标识（保留常见编码器字面量提示，同时兼容后端动态下发值） */
export type PublishEncoder =
  | "auto"
  | "libx264"
  | "h264_nvenc"
  | "h264_videotoolbox"
  | "h264_qsv"
  | (string & {});

/** 单路视频流完整配置（涵盖拉流、缩放、重连、推流编码、绑定的推理服务 ID 与单流后处理规则链） */
export interface StreamItemConfig {
  stream_id: string;
  station_id?: string;
  name: string;
  rtsp_url: string;
  enabled: boolean;
  target_fps: number;
  width: number | null;
  height: number | null;
  aspect_mode: "keep" | "stretch" | "letterbox" | "center_crop";
  transport: "tcp" | "udp";
  read_timeout_sec: number;
  reconnect: ReconnectConfig;
  publish_enabled: boolean;
  publish_fps: number;
  publish_width: number;
  publish_height: number;
  publish_bitrate: string;
  publish_encoder: PublishEncoder;
  inference_service_id: string;
  rules: RuleBindingConfig[];
}

/** 后端下发的 JSON Schema 单字段描述，用于动态渲染推理/规则参数表单 */
export interface JsonSchemaProperty {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  enum?: unknown[];
}

/** 推理客户端元信息（含展示名称、输出模式与参数 Schema） */
export interface InferenceMeta {
  name: string;
  label: string;
  description: string;
  output_mode: "json" | "image";
  params_schema: {
    type?: string;
    properties?: Record<string, JsonSchemaProperty>;
    required?: string[];
  };
}

/** 后处理状态机节点元信息（由后端 RuleSpec.state_machine 本地化下发） */
export interface StateNodeSpec {
  id: string;
  label: string;
  label_key: string;
  kind: "start" | "normal" | "end" | "error";
  camera_hint: string | null;
}

/** 后处理状态机有向边元信息（支持线性 forward、条件分支 branch 与异常回退 rollback） */
export interface StateTransitionSpec {
  from_id: string;
  to_id: string;
  label: string | null;
  label_key: string | null;
  kind: "forward" | "branch" | "rollback";
}

/** 后处理规则状态机拓扑声明 */
export interface StateMachineSpec {
  is_linear: boolean;
  nodes: StateNodeSpec[];
  transitions: StateTransitionSpec[];
}

/** 单条后处理规则的实时状态机运行态快照（单流/跨流通用） */
export interface RuleStateSnapshot {
  state_key: string;
  scope: "single" | "multi";
  owner_id: string;
  rule_name: string;
  binding_index?: number;
  rule_label_key: string;
  stream_ids: string[];
  current_state: string;
  visited_states: string[];
  status: "idle" | "active" | "completed" | "fault";
  entered_at: number;
  updated_at: number;
  cycle_count: number;
  detail: string;
  detail_key: string | null;
  detail_params: Record<string, unknown>;
}

/** 后处理规则元信息（单流/跨流通用，声明兼容的推理输出模式与可选状态机拓扑） */
export interface RuleMeta {
  name: string;
  scope: "single" | "multi";
  label: string;
  description: string;
  supported_modes: Array<"json" | "image">;
  params_schema: {
    type?: string;
    properties?: Record<string, JsonSchemaProperty>;
    required?: string[];
  };
  state_machine?: StateMachineSpec | null;
}

/** 流配置元信息（由 /api/streams/meta 下发，驱动表单下拉选项与默认编码器推荐） */
export interface StreamsMeta {
  inference_drivers: InferenceMeta[];
  inference_services: InferenceServiceConfig[];
  single_rules: RuleMeta[];
  multi_rules: RuleMeta[];
  active_multi_rules?: MultiStreamRuleConfig[];
  recommended_encoder: string;
  encoders: string[];
  aspect_modes: Array<"keep" | "stretch" | "letterbox" | "center_crop">;
  transports: Array<"tcp" | "udp">;
}

/** RTSP 连通性探测结果（由 /api/streams/probe 返回流分辨率、帧率与编码格式） */
export interface RtspProbeResult {
  ok: boolean;
  width?: number;
  height?: number;
  fps?: number;
  codec?: string;
  error?: string;
}

export type BizLogLevel = "INFO" | "WARNING" | "ERROR";

/** 业务日志条目（SSE 实时推送与历史复盘共用结构，含后端去重计数 repeat_count 与排障提示 hint） */
export interface BizLogEntry {
  id: string;
  ts: string;
  level: BizLogLevel;
  stream_id: string | null;
  stream_name: string | null;
  message: string;
  message_key?: string | null;
  message_params?: Record<string, unknown>;
  error_code: string | null;
  hint: string | null;
  repeat_count: number;
  voice?: VoicePayload | null;
  rule_id?: string | null;
  rule_name?: string | null;
  rule_scope?: "single" | "multi" | null;
  related_stream_ids?: string[];
}

/** 监控电视墙支持的分屏布局模式 */
export type WallLayout = "1x1" | "2x2" | "3x3" | "1+5";

/** 统一 4xx/5xx 错误响应信封（2xx 成功响应直接返回裸 JSON 业务对象） */
export interface ApiErrorEnvelope {
  code: string;
  message: string;
  trace_id?: string | null;
  data?: unknown;
}

/** 单个班次时段定义（支持跨午夜班次如 20:00 -> 08:00） */
export interface ShiftSlot {
  shift_id: string;
  name: string;
  start_time: string;
  end_time: string;
}

/** 某个工位（或 "_default" 全局默认）的班次列表 */
export interface StationShiftsConfig {
  station_id: string;
  shifts: ShiftSlot[];
}

export interface StatsKpi {
  compliant: number;
  non_compliant: number;
  total: number;
  compliance_rate: number;
}

export interface StatsTrendPoint {
  biz_date: string;
  shift_id: string;
  shift_name: string;
  compliant: number;
  non_compliant: number;
  total: number;
}

export interface StationStatRow {
  station_id: string;
  compliant: number;
  non_compliant: number;
  total: number;
  compliance_rate: number;
}

export interface StatsSummaryData {
  start_date: string;
  end_date: string;
  kpi: StatsKpi;
  trend: StatsTrendPoint[];
  stations: StationStatRow[];
  available_stations: string[];
  available_shifts: Array<{ shift_id: string; shift_name: string }>;
}

export interface StatsEventItem {
  id: string;
  ts: string;
  biz_date: string | null;
  shift_id: string | null;
  shift_name: string | null;
  station_id: string | null;
  stream_id: string;
  outcome: "compliant" | "non_compliant" | null;
  event_type: string;
  level: string;
  summary: string;
  image_path: string | null;
  has_snapshot: boolean;
  detail: Record<string, unknown>;
}
