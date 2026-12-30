export type VoicePriority = "low" | "normal" | "high" | "urgent";

export type VoiceScope = "all" | "visible" | "focus";

export type VoiceProviderId = "audio-url" | "web-speech" | "electron-native" | "beep-fallback";

/** 后端规则引擎通过 SSE 下发的标准语音播报载荷 */
export interface VoicePayload {
  text: string;
  text_key?: string | null;
  text_params?: Record<string, unknown>;
  priority?: VoicePriority;
  interrupt?: boolean;
  dedup_key?: string | null;
  cooldown_sec?: number;
  audio_url?: string | null;
}

export interface VoiceSpeakOptions {
  locale: string;
  rate: number;
  volume: number;
  priority: VoicePriority;
  audioUrl?: string | null;
}

/** 跨客户端语音播报驱动统一接口（策略模式，支持自动降级与扩展） */
export interface VoiceProvider {
  readonly id: VoiceProviderId;
  isSupported(): boolean;
  speak(text: string, opts: VoiceSpeakOptions): Promise<void>;
  stop(): void;
}
