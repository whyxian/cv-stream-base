export type StreamState =
  | "IDLE"
  | "CONNECTING"
  | "RUNNING"
  | "RECONNECTING"
  | "ERROR"
  | "STOPPED";

export interface PlayUrls {
  webrtc_whep?: string;
  webrtc_page?: string;
  hls?: string;
  rtsp?: string;
}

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

export interface ReconnectConfig {
  max_retries: number;
  base_delay_sec: number;
  max_delay_sec: number;
  backoff_factor: number;
}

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

export interface JsonSchemaProperty {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  enum?: unknown[];
}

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

export interface StreamsMeta {
  adapters: AdapterMeta[];
  recommended_encoder: string;
  encoders: string[];
  aspect_modes: Array<"keep" | "stretch" | "letterbox" | "center_crop">;
  transports: Array<"tcp" | "udp">;
}

export interface RtspProbeResult {
  ok: boolean;
  width?: number;
  height?: number;
  fps?: number;
  codec?: string;
  error?: string;
}

export type BizLogLevel = "INFO" | "WARNING" | "ERROR";

export interface BizLogEntry {
  id: string;
  ts: string;
  level: BizLogLevel;
  stream_id: string | null;
  stream_name: string | null;
  message: string;
  error_code: string | null;
  hint: string | null;
  repeat_count: number;
}

export type WallLayout = "1x1" | "2x2" | "3x3" | "1+5";
