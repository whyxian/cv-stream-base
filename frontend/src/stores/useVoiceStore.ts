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

const DEFAULT_PREFS: PersistedVoicePrefs = {
  enabled: true,
  volume: 0.9,
  rate: 1.05,
  scope: "all",
  mutedStreamIds: [],
};

const clampNum = (val: unknown, min: number, max: number, fallback: number): number =>
  typeof val === "number" && Number.isFinite(val) ? Math.max(min, Math.min(max, val)) : fallback;

function loadPrefs(): PersistedVoicePrefs {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_PREFS;
    const p = JSON.parse(raw) as Partial<PersistedVoicePrefs>;
    return {
      enabled: typeof p.enabled === "boolean" ? p.enabled : DEFAULT_PREFS.enabled,
      volume: clampNum(p.volume, 0, 1, DEFAULT_PREFS.volume),
      rate: clampNum(p.rate, 0.7, 1.5, DEFAULT_PREFS.rate),
      scope: p.scope === "focus" ? "focus" : "all",
      mutedStreamIds: Array.isArray(p.mutedStreamIds)
        ? p.mutedStreamIds.filter((id): id is string => typeof id === "string")
        : [],
    };
  } catch {
    return DEFAULT_PREFS;
  }
}

function savePrefs(prefs: PersistedVoicePrefs): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // 忽略持久化异常
  }
}

interface VoiceStoreState extends PersistedVoicePrefs {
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

// 全局唯一语音调度实例：独立于 React 渲染周期，避免重复创建或中断播报
let announcerRef: VoiceAnnouncer | null = null;
function getAnnouncer(): VoiceAnnouncer {
  if (!announcerRef) {
    announcerRef = new VoiceAnnouncer(({ speakingText, providerId }) => {
      useVoiceStore.setState((s) => ({
        speakingText,
        activeProviderId: providerId ?? s.activeProviderId,
      }));
    });
  }
  return announcerRef;
}

export const useVoiceStore = create<VoiceStoreState>((set, get) => {
  const updatePrefs = (patch: Partial<PersistedVoicePrefs>) => {
    const { enabled, volume, rate, scope, mutedStreamIds } = get();
    const next = { enabled, volume, rate, scope, mutedStreamIds, ...patch };
    savePrefs(next);
    set(patch);
  };

  return {
    ...loadPrefs(),
    activeProviderId: getAnnouncer().detectPreferredProviderId(),
    speakingText: null,

    setEnabled: (enabled) => {
      if (!enabled) getAnnouncer().stopAll();
      updatePrefs({ enabled });
    },
    toggleEnabled: () => get().setEnabled(!get().enabled),
    setVolume: (volume) => updatePrefs({ volume: clampNum(volume, 0, 1, DEFAULT_PREFS.volume) }),
    setRate: (rate) => updatePrefs({ rate: clampNum(rate, 0.7, 1.5, DEFAULT_PREFS.rate) }),
    setScope: (scope) => updatePrefs({ scope }),

    toggleStreamMuted: (streamId) => {
      const { mutedStreamIds } = get();
      const exists = mutedStreamIds.includes(streamId);
      if (!exists) getAnnouncer().stopStream(streamId);
      updatePrefs({
        mutedStreamIds: exists
          ? mutedStreamIds.filter((id) => id !== streamId)
          : [...mutedStreamIds, streamId],
      });
    },

    stopAll: () => getAnnouncer().stopAll(),

    testSpeak: () => {
      const { volume, rate } = get();
      getAnnouncer().enqueue(
        t("ui.voice.test_phrase"),
        { locale: getCurrentLocale(), rate, volume, priority: "high" },
        { interrupt: true, cooldownSec: 0 },
      );
    },

    handleIncomingLog: (entry) => {
      const voice = entry.voice;
      if (!voice) return;
      const { enabled, volume, rate, scope, mutedStreamIds } = get();
      if (!enabled) return;
      if (entry.stream_id && mutedStreamIds.includes(entry.stream_id)) return;

      // 仅播报当前焦点画面时，忽略其他单路流告警（全局跨流告警 stream_id=null 仍播报）
      if (scope === "focus" && entry.stream_id) {
        const activeId = useStreamStore.getState().activeStreamId;
        if (!activeId || entry.stream_id !== activeId) return;
      }

      const locale = getCurrentLocale();
      const sentinel = "\0__VOICE_KEY_MISSING__";
      const fromKey = voice.text_key
        ? tDynamic(voice.text_key, voice.text_params, sentinel)
        : sentinel;
      const resolvedText = (fromKey !== sentinel ? fromKey : voice.text) || "";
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
  };
});
