/** 视频流生命周期状态（与后端 Pipeline 状态机保持一致） */
export type StreamState =
  | "IDLE"
  | "CONNECTING"
  | "RUNNING"
  | "RECONNECTING"
  | "ERROR"
  | "STOPPED";

/** 后端 MediaMTX 暴露的多协议播放地址集合（前端默认优先使用 webrtc_whep） */
export interface PlayUrls {
  webrtc_whep?: string;
  webrtc_page?: string;
  hls?: string;
  rtsp?: string;
}

/** 单路视频流运行态摘要（由 /api/streams 轮询返回，用于列表、电视墙与指标展示） */
export interface StreamSummary {
  stream_id: string;
  name: string;
  rtsp_url?: string;
  enabled?: boolean;
  adapter: string;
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

/** 单路视频流完整配置（涵盖拉流、缩放、重连、推流编码与算法参数，用于 CRUD 与导入导出） */
export interface StreamItemConfig {
  stream_id: string;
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
  publish_encoder: string;
  adapter: string;
  adapter_params: Record<string, unknown>;
}

/** 后端下发的 JSON Schema 单字段描述，用于动态渲染算法参数表单 */
export interface JsonSchemaProperty {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  enum?: unknown[];
}

/** 算法适配器元信息（含展示名称与参数 Schema，避免前端硬编码算法字段） */
export interface AdapterMeta {
  name: string;
  label: string;
  description: string;
  params_schema: {
    type?: string;
    properties?: Record<string, JsonSchemaProperty>;
    required?: string[];
  };
}

/** 流配置元信息（由 /api/streams/meta 下发，驱动表单下拉选项与默认编码器推荐） */
export interface StreamsMeta {
  adapters: AdapterMeta[];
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
}

/** 监控电视墙支持的分屏布局模式 */
export type WallLayout = "1x1" | "2x2" | "3x3" | "1+5";
