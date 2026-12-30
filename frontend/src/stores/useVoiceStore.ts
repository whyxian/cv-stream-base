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
  mutedRuleKeys: string[];
}

const DEFAULT_PREFS: PersistedVoicePrefs = {
  enabled: true,
  volume: 0.9,
  rate: 1.05,
  scope: "all",
  mutedRuleKeys: [],
};

/** 构造单流后处理规则的客户端语音静音键 */
export function makeSingleRuleVoiceKey(streamId: string, rule: string): string {
  return `single:${streamId}:${rule}`;
}

/** 构造跨摄像头联合后处理规则的客户端语音静音键（跨画面共享） */
export function makeMultiRuleVoiceKey(ruleId: string): string {
  return `multi:${ruleId}`;
}

/** 解析业务日志条目对应的语音静音键；无规则归属的系统日志返回 null */
export function resolveEntryVoiceRuleKey(entry: BizLogEntry): string | null {
  if (entry.rule_scope === "multi" && entry.rule_id) {
    return makeMultiRuleVoiceKey(entry.rule_id);
  }
  if (entry.rule_id && entry.stream_id) {
    return makeSingleRuleVoiceKey(entry.stream_id, entry.rule_id);
  }
  return null;
}

/** 收集日志条目关联的全部摄像头 ID（跨流规则合并 related_stream_ids 与触发路 stream_id） */
export function resolveEntryStreamIds(entry: BizLogEntry): string[] {
  const seen = new Set<string>();
  if (Array.isArray(entry.related_stream_ids)) {
    for (const sid of entry.related_stream_ids) {
      if (typeof sid === "string" && sid) seen.add(sid);
    }
  }
  if (entry.stream_id) seen.add(entry.stream_id);
  return Array.from(seen);
}

const clampNum = (val: unknown, min: number, max: number, fallback: number): number =>
  typeof val === "number" && Number.isFinite(val) ? Math.max(min, Math.min(max, val)) : fallback;

function normalizeScope(raw: unknown): VoiceScope {
  if (raw === "visible" || raw === "focus") return raw;
  return "all";
}

function sameStringList(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function loadPrefs(): PersistedVoicePrefs {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_PREFS;
    const p = JSON.parse(raw) as Partial<PersistedVoicePrefs>;
    return {
      enabled: typeof p.enabled === "boolean" ? p.enabled : DEFAULT_PREFS.enabled,
      volume: clampNum(p.volume, 0, 1, DEFAULT_PREFS.volume),
      rate: clampNum(p.rate, 0.7, 1.5, DEFAULT_PREFS.rate),
      scope: normalizeScope(p.scope),
      mutedRuleKeys: Array.isArray(p.mutedRuleKeys)
        ? p.mutedRuleKeys.filter((k): k is string => typeof k === "string" && k.length > 0)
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

function isEntryInScope(
  scope: VoiceScope,
  entryStreamIds: string[],
  visibleStreamIds: string[],
): boolean {
  if (scope === "all" || entryStreamIds.length === 0) return true;
  if (scope === "visible") {
    return entryStreamIds.some((id) => visibleStreamIds.includes(id));
  }
  const activeId = useStreamStore.getState().activeStreamId;
  return Boolean(activeId) && entryStreamIds.includes(activeId ?? "");
}

interface VoiceStoreState extends PersistedVoicePrefs {
  /** 当前监控页面实际展示上墙的摄像头 ID 列表（仅内存态，不持久化） */
  visibleStreamIds: string[];
  activeProviderId: VoiceProviderId;
  speakingText: string | null;
  autoplayBlocked: boolean;
  setEnabled: (enabled: boolean) => void;
  toggleEnabled: () => void;
  setVolume: (volume: number) => void;
  setRate: (rate: number) => void;
  setScope: (scope: VoiceScope) => void;
  setVisibleStreamIds: (streamIds: string[]) => void;
  toggleRuleMuted: (ruleKey: string) => void;
  setRulesMuted: (ruleKeys: string[], muted: boolean) => void;
  unlockAudio: () => void;
  stopAll: () => void;
  testSpeak: () => void;
  handleIncomingLog: (entry: BizLogEntry) => void;
}

// 全局唯一语音调度实例：独立于 React 渲染周期，避免重复创建或中断播报
let announcerRef: VoiceAnnouncer | null = null;
function getAnnouncer(): VoiceAnnouncer {
  if (!announcerRef) {
    announcerRef = new VoiceAnnouncer(({ speakingText, providerId, autoplayBlocked }) => {
      useVoiceStore.setState((s) => ({
        speakingText,
        activeProviderId: providerId ?? s.activeProviderId,
        ...(typeof autoplayBlocked === "boolean" ? { autoplayBlocked } : {}),
      }));
    });
  }
  return announcerRef;
}

/** 仅供单元测试调用，用于注入或重置底层语音调度器 */
export function _setVoiceAnnouncerForTest(announcer: VoiceAnnouncer | null): void {
  announcerRef = announcer;
}

export const useVoiceStore = create<VoiceStoreState>((set, get) => {
  const updatePrefs = (patch: Partial<PersistedVoicePrefs>) => {
    const { enabled, volume, rate, scope, mutedRuleKeys } = get();
    const next = { enabled, volume, rate, scope, mutedRuleKeys, ...patch };
    savePrefs(next);
    set(patch);
  };

  return {
    ...loadPrefs(),
    visibleStreamIds: [],
    activeProviderId: getAnnouncer().detectPreferredProviderId(),
    speakingText: null,
    autoplayBlocked: false,

    setEnabled: (enabled) => {
      if (!enabled) getAnnouncer().stopAll();
      updatePrefs({ enabled });
    },
    toggleEnabled: () => get().setEnabled(!get().enabled),
    setVolume: (volume) => updatePrefs({ volume: clampNum(volume, 0, 1, DEFAULT_PREFS.volume) }),
    setRate: (rate) => updatePrefs({ rate: clampNum(rate, 0.7, 1.5, DEFAULT_PREFS.rate) }),
    setScope: (scope) => updatePrefs({ scope }),

    setVisibleStreamIds: (streamIds) => {
      const unique = Array.from(new Set(streamIds.filter((id) => typeof id === "string" && id)));
      if (sameStringList(get().visibleStreamIds, unique)) return;
      set({ visibleStreamIds: unique });
    },

    toggleRuleMuted: (ruleKey) => {
      if (!ruleKey) return;
      const { mutedRuleKeys } = get();
      const exists = mutedRuleKeys.includes(ruleKey);
      if (!exists) getAnnouncer().stopRuleKey(ruleKey);
      updatePrefs({
        mutedRuleKeys: exists
          ? mutedRuleKeys.filter((k) => k !== ruleKey)
          : [...mutedRuleKeys, ruleKey],
      });
    },

    setRulesMuted: (ruleKeys, muted) => {
      const targets = Array.from(new Set(ruleKeys.filter(Boolean)));
      if (targets.length === 0) return;
      const { mutedRuleKeys } = get();
      const targetSet = new Set(targets);
      if (muted) {
        for (const key of targets) {
          if (!mutedRuleKeys.includes(key)) getAnnouncer().stopRuleKey(key);
        }
        const next = Array.from(new Set([...mutedRuleKeys, ...targets]));
        if (sameStringList(mutedRuleKeys, next)) return;
        updatePrefs({ mutedRuleKeys: next });
        return;
      }
      const next = mutedRuleKeys.filter((k) => !targetSet.has(k));
      if (sameStringList(mutedRuleKeys, next)) return;
      updatePrefs({ mutedRuleKeys: next });
    },

    unlockAudio: () => {
      set({ autoplayBlocked: false });
      const { volume, rate } = get();
      getAnnouncer().enqueue(
        t("ui.voice.test_phrase"),
        { locale: getCurrentLocale(), rate, volume, priority: "high" },
        { interrupt: true, cooldownSec: 0 },
      );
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
      const { enabled, volume, rate, scope, mutedRuleKeys, visibleStreamIds } = get();
      if (!enabled) return;

      const ruleKey = resolveEntryVoiceRuleKey(entry);
      if (ruleKey && mutedRuleKeys.includes(ruleKey)) return;

      const entryStreamIds = resolveEntryStreamIds(entry);
      if (!isEntryInScope(scope, entryStreamIds, visibleStreamIds)) return;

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
          ruleKey,
        },
      );
    },
  };
});
