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
