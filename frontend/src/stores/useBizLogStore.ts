import { create } from "zustand";
import { buildBizLogSseUrl } from "../sdk/api";
import type { BizLogEntry, RuleStateSnapshot } from "../types";
import { useRuleStateStore } from "./useRuleStateStore";
import { useVoiceStore } from "./useVoiceStore";

export type SseStatus = "disconnected" | "connecting" | "connected";

const MAX_IN_MEMORY_LOGS = 500;
const MAX_CLEARED_IDS = 1000;
const MAX_CONSECUTIVE_FAST_FAILURES = 5;
const FAST_FAILURE_WINDOW_MS = 2000;
const SLOW_RETRY_INTERVAL_MS = 30_000;

interface BizLogStoreState {
  entries: BizLogEntry[];
  sseStatus: SseStatus;
  connectedUrl: string | null;
  connect: (apiBaseUrl: string) => void;
  reconnect: () => void;
  disconnect: () => void;
  clear: (streamId?: string) => void;
}

// 全局仅维护一条 SSE 长连接、重连定时器与内存去重集，放在 Store 外部避免非视图状态变更触发 React 重渲染
let activeEventSource: EventSource | null = null;
let activeRawSseUrl: string | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let reconnectAttempt = 0;
let consecutiveFastFailures = 0;
let lastOpenAt = 0;
let lastApiBaseUrl: string | null = null;
const seenIds = new Set<string>();
const clearedIds = new Set<string>();

const normalizeBaseUrl = (url: string): string => url.trim().replace(/\/+$/, "");

function sanitizeSseUrl(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl, "http://localhost");
    parsed.searchParams.delete("token");
    return /^https?:\/\//i.test(rawUrl) ? parsed.toString() : `${parsed.pathname}${parsed.search}`;
  } catch {
    return rawUrl.replace(/([?&])token=[^&]*(&?)/, (_m, sep, trailing) => (trailing ? sep : ""));
  }
}

function recordClearedId(id: string): void {
  if (clearedIds.has(id)) clearedIds.delete(id);
  clearedIds.add(id);
  while (clearedIds.size > MAX_CLEARED_IDS) {
    const oldest = clearedIds.values().next().value;
    if (oldest === undefined) break;
    clearedIds.delete(oldest);
  }
}

function clearReconnectTimer(): void {
  if (reconnectTimer !== null) {
    globalThis.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
}

function onSseJson<T>(es: EventSource, event: string, handler: (data: T) => void): void {
  es.addEventListener(event, (evt) => {
    if (activeEventSource !== es) return;
    try {
      handler(JSON.parse((evt as MessageEvent<string>).data) as T);
    } catch {
      // 忽略格式异常的 SSE 消息
    }
  });
}

export const useBizLogStore = create<BizLogStoreState>((set, get) => ({
  entries: [],
  sseStatus: "disconnected",
  connectedUrl: null,

  connect: (apiBaseUrl) => {
    const normalizedBaseUrl = normalizeBaseUrl(apiBaseUrl);
    const url = buildBizLogSseUrl(normalizedBaseUrl, 150);
    if (activeEventSource && activeRawSseUrl === url) return;

    const isServerSwitch = lastApiBaseUrl !== null && lastApiBaseUrl !== normalizedBaseUrl;
    lastApiBaseUrl = normalizedBaseUrl;
    get().disconnect();

    if (isServerSwitch) {
      clearedIds.clear();
      set({ entries: [] });
      useRuleStateStore.getState().setMeta(null);
    } else {
      for (const entry of get().entries) seenIds.add(entry.id);
    }

    const openEventSource = () => {
      if (activeEventSource) {
        activeEventSource.close();
        activeEventSource = null;
      }

      // 每次建连/退避重连时重新拼接 SSE URL，确保携带最新 apiToken；对外仅暴露脱敏后 URL
      const currentUrl = buildBizLogSseUrl(normalizedBaseUrl, 150);
      activeRawSseUrl = currentUrl;
      lastOpenAt = Date.now();
      set({ sseStatus: "connecting", connectedUrl: sanitizeSseUrl(currentUrl) });
      const es = new EventSource(currentUrl);
      activeEventSource = es;

      es.onopen = () => {
        if (activeEventSource !== es) return;
        lastOpenAt = Date.now();
        reconnectAttempt = 0;
        consecutiveFastFailures = 0;
        set({ sseStatus: "connected" });
      };

      onSseJson<BizLogEntry>(es, "biz_log", (entry) => {
        if (!entry || typeof entry.id !== "string") return;
        if (seenIds.has(entry.id) || clearedIds.has(entry.id)) return;
        seenIds.add(entry.id);
        if (entry.voice) useVoiceStore.getState().handleIncomingLog(entry);
        set((state) => {
          const next = [...state.entries, entry];
          if (next.length > MAX_IN_MEMORY_LOGS) {
            for (const item of next.splice(0, next.length - MAX_IN_MEMORY_LOGS)) {
              seenIds.delete(item.id);
            }
          }
          return { entries: next };
        });
      });

      onSseJson<RuleStateSnapshot[]>(es, "rule_state_snapshot", (items) => {
        if (Array.isArray(items)) useRuleStateStore.getState().replaceAll(items);
      });

      onSseJson<RuleStateSnapshot>(es, "rule_state", (snap) => {
        if (snap && typeof snap.state_key === "string") useRuleStateStore.getState().upsert(snap);
      });

      es.onerror = () => {
        if (activeEventSource !== es) return;
        set({ sseStatus: "connecting" });
        if (es.readyState !== EventSource.CLOSED) return;
        es.close();
        activeEventSource = null;
        consecutiveFastFailures =
          Date.now() - lastOpenAt < FAST_FAILURE_WINDOW_MS ? consecutiveFastFailures + 1 : 0;
        const slowRetry = consecutiveFastFailures >= MAX_CONSECUTIVE_FAST_FAILURES;
        if (slowRetry) {
          activeRawSseUrl = null;
          set({ sseStatus: "disconnected" });
        }
        if (reconnectTimer === null) {
          const delayMs = slowRetry
            ? SLOW_RETRY_INTERVAL_MS
            : Math.min(30_000, 1000 * 2 ** reconnectAttempt++);
          reconnectTimer = globalThis.setTimeout(() => {
            reconnectTimer = null;
            if (get().connectedUrl !== null && lastApiBaseUrl === normalizedBaseUrl) {
              openEventSource();
            }
          }, delayMs);
        }
      };
    };

    openEventSource();
  },

  reconnect: () => {
    if (lastApiBaseUrl === null) return;
    clearReconnectTimer();
    reconnectAttempt = 0;
    consecutiveFastFailures = 0;
    activeRawSseUrl = null;
    get().connect(lastApiBaseUrl);
  },

  disconnect: () => {
    clearReconnectTimer();
    reconnectAttempt = 0;
    consecutiveFastFailures = 0;
    activeRawSseUrl = null;
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    seenIds.clear();
    useRuleStateStore.getState().clear();
    set({ sseStatus: "disconnected", connectedUrl: null });
  },

  // 全量清空或按单路 streamId 清理时，记录已清理 ID 防止 SSE 重连补发复活旧日志
  clear: (streamId) => {
    if (!streamId) {
      for (const entry of get().entries) recordClearedId(entry.id);
      seenIds.clear();
      set({ entries: [] });
      return;
    }
    set((state) => {
      const kept: BizLogEntry[] = [];
      for (const entry of state.entries) {
        const matches =
          entry.stream_id === streamId || Boolean(entry.related_stream_ids?.includes(streamId));
        if (matches) {
          seenIds.delete(entry.id);
          recordClearedId(entry.id);
        } else {
          kept.push(entry);
        }
      }
      return { entries: kept };
    });
  },
}));
