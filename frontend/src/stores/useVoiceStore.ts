import { create } from "zustand";
import { getCurrentLocale, t, tDynamic } from "../i18n";
import type { BizLogEntry } from "../types";
import { VoiceAnnouncer, type VoiceProviderId, type VoiceScope } from "../voice";
import { useStreamStore } from "./useStreamStore";

const STORAGE_KEY = "cv_stream_voice_prefs";

interface PersistedVoicePrefs {
  enabled: boolean;
  volume: number;
  rate: number;
  scope: VoiceScope;
  mutedStreamIds: string[];
}

function loadPrefs(): PersistedVoicePrefs {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<PersistedVoicePrefs>;
      return {
        enabled: typeof parsed.enabled === "boolean" ? parsed.enabled : true,
        volume:
          typeof parsed.volume === "number" && Number.isFinite(parsed.volume)
            ? Math.max(0, Math.min(1, parsed.volume))
            : 0.9,
        rate:
          typeof parsed.rate === "number" && Number.isFinite(parsed.rate)
            ? Math.max(0.7, Math.min(1.5, parsed.rate))
            : 1.05,
        scope: parsed.scope === "focus" ? "focus" : "all",
        mutedStreamIds: Array.isArray(parsed.mutedStreamIds)
          ? parsed.mutedStreamIds.filter((id): id is string => typeof id === "string")
          : [],
      };
    }
  } catch {
    // 忽略 localStorage 不可用场景
  }
  return { enabled: true, volume: 0.9, rate: 1.05, scope: "all", mutedStreamIds: [] };
}

function savePrefs(prefs: PersistedVoicePrefs): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // 忽略持久化异常
  }
}

interface VoiceStoreState {
  enabled: boolean;
  volume: number;
  rate: number;
  scope: VoiceScope;
  mutedStreamIds: string[];
  activeProviderId: VoiceProviderId;
  speakingText: string | null;
  setEnabled: (enabled: boolean) => void;
  toggleEnabled: () => void;
  setVolume: (volume: number) => void;
  setRate: (rate: number) => void;
  setScope: (scope: VoiceScope) => void;
  toggleStreamMuted: (streamId: string) => void;
  stopAll: () => void;
  testSpeak: () => void;
  handleIncomingLog: (entry: BizLogEntry) => void;
}

const initialPrefs = loadPrefs();

// 全局唯一语音调度实例：独立于 React 渲染周期，避免重复创建或中断播报
let announcerRef: VoiceAnnouncer | null = null;

function getAnnouncer(): VoiceAnnouncer {
  if (!announcerRef) {
    announcerRef = new VoiceAnnouncer(({ speakingText, providerId }) => {
      useVoiceStore.setState((state) => ({
        speakingText,
        activeProviderId: providerId ?? state.activeProviderId,
      }));
    });
  }
  return announcerRef;
}

export const useVoiceStore = create<VoiceStoreState>((set, get) => ({
  ...initialPrefs,
  activeProviderId: getAnnouncer().detectPreferredProviderId(),
  speakingText: null,

  setEnabled: (enabled) => {
    if (!enabled) {
      getAnnouncer().stopAll();
    }
    const { volume, rate, scope, mutedStreamIds } = get();
    savePrefs({ enabled, volume, rate, scope, mutedStreamIds });
    set({ enabled });
  },

  toggleEnabled: () => {
    get().setEnabled(!get().enabled);
  },

  setVolume: (volume) => {
    const clamped = Math.max(0, Math.min(1, Number.isFinite(volume) ? volume : 0.9));
    const { enabled, rate, scope, mutedStreamIds } = get();
    savePrefs({ enabled, volume: clamped, rate, scope, mutedStreamIds });
    set({ volume: clamped });
  },

  setRate: (rate) => {
    const clamped = Math.max(0.7, Math.min(1.5, Number.isFinite(rate) ? rate : 1.05));
    const { enabled, volume, scope, mutedStreamIds } = get();
    savePrefs({ enabled, volume, rate: clamped, scope, mutedStreamIds });
    set({ rate: clamped });
  },

  setScope: (scope) => {
    const { enabled, volume, rate, mutedStreamIds } = get();
    savePrefs({ enabled, volume, rate, scope, mutedStreamIds });
    set({ scope });
  },

  toggleStreamMuted: (streamId) => {
    const { enabled, volume, rate, scope, mutedStreamIds } = get();
    const exists = mutedStreamIds.includes(streamId);
    const nextMuted = exists
      ? mutedStreamIds.filter((id) => id !== streamId)
      : [...mutedStreamIds, streamId];
    if (!exists) {
      getAnnouncer().stopStream(streamId);
    }
    savePrefs({ enabled, volume, rate, scope, mutedStreamIds: nextMuted });
    set({ mutedStreamIds: nextMuted });
  },

  stopAll: () => {
    getAnnouncer().stopAll();
  },

  testSpeak: () => {
    const { volume, rate } = get();
    const locale = getCurrentLocale();
    getAnnouncer().enqueue(
      t("ui.voice.test_phrase"),
      {
        locale,
        rate,
        volume,
        priority: "high",
      },
      { interrupt: true, cooldownSec: 0 },
    );
  },

  handleIncomingLog: (entry) => {
    const voice = entry.voice;
    if (!voice) return;

    const { enabled, volume, rate, scope, mutedStreamIds } = get();
    if (!enabled) return;

    // 0) 若该路摄像头已在视频画面右上角单独静音，跳过单路播报
    if (entry.stream_id && mutedStreamIds.includes(entry.stream_id)) {
      return;
    }

    // 1) 若设置为“仅播报当前焦点画面”，忽略其他单路流告警；无焦点画面时不播报任何单路流（全局跨流告警 stream_id=null 仍播报）
    if (scope === "focus" && entry.stream_id) {
      const activeId = useStreamStore.getState().activeStreamId;
      if (!activeId || entry.stream_id !== activeId) {
        return;
      }
    }

    // 2) 按当前界面语言实时翻译 text_key，未命中时仅回退后端渲染好的默认 text（避免把原始 key 念出声）
    const locale = getCurrentLocale();
    const missingSentinel = "\0__VOICE_KEY_MISSING__";
    const fromKey = voice.text_key
      ? tDynamic(voice.text_key, voice.text_params, missingSentinel)
      : missingSentinel;
    const resolvedText = (fromKey !== missingSentinel ? fromKey : voice.text) || "";
    if (!resolvedText && !voice.audio_url) return;

    getAnnouncer().enqueue(
      resolvedText,
      {
        locale,
        rate,
        volume,
        priority: voice.priority ?? "normal",
        audioUrl: voice.audio_url ?? null,
      },
      {
        interrupt: Boolean(voice.interrupt),
        dedupKey: voice.dedup_key ?? `${entry.stream_id ?? "global"}:${resolvedText}`,
        cooldownSec: voice.cooldown_sec ?? 5,
        streamId: entry.stream_id ?? null,
      },
    );
  },
}));
