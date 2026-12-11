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

interface BizLogStoreState {
  entries: BizLogEntry[];
  sseStatus: SseStatus;
  connectedUrl: string | null;
  connect: (apiBaseUrl: string) => void;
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

function normalizeBaseUrl(url: string): string {
  return url.trim().replace(/\/+$/, "");
}

function sanitizeSseUrl(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl, "http://localhost");
    parsed.searchParams.delete("token");
    if (/^https?:\/\//i.test(rawUrl)) {
      return parsed.toString();
    }
    return `${parsed.pathname}${parsed.search}`;
  } catch {
    return rawUrl.replace(/([?&])token=[^&]*(&?)/, (_m, sep, trailing) => (trailing ? sep : ""));
  }
}

function recordClearedId(id: string): void {
  if (clearedIds.has(id)) {
    clearedIds.delete(id);
  }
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

export const useBizLogStore = create<BizLogStoreState>((set, get) => ({
  entries: [],
  sseStatus: "disconnected",
  connectedUrl: null,

  connect: (apiBaseUrl) => {
    const normalizedBaseUrl = normalizeBaseUrl(apiBaseUrl);
    const url = buildBizLogSseUrl(normalizedBaseUrl, 150);
    // 1) 幂等复用：目标地址（含鉴权参数）未变且连接已存在时直接返回，防止多处挂载重复建连
    if (activeEventSource && activeRawSseUrl === url) {
      return;
    }

    const isServerSwitch = lastApiBaseUrl !== null && lastApiBaseUrl !== normalizedBaseUrl;
    lastApiBaseUrl = normalizedBaseUrl;

    // 2) 切换后端地址前先关闭旧连接；若服务器地址发生切换则同步清空旧日志条目与状态机快照，
    //    否则从保留条目重建 seenIds 防止同源重连补发 150 条重复日志
    get().disconnect();
    if (isServerSwitch) {
      clearedIds.clear();
      set({ entries: [] });
      useRuleStateStore.getState().setMeta(null);
    } else {
      for (const entry of get().entries) {
        seenIds.add(entry.id);
      }
    }

    const openEventSource = () => {
      if (activeEventSource) {
        activeEventSource.close();
        activeEventSource = null;
      }

      // 每次建连/退避重连时重新拼接 SSE URL，确保能携带最新 apiToken；对外状态仅暴露脱敏后 URL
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

      // 3) 消费 biz_log 事件：按 entry.id 内存去重，超出上限时按 FIFO 淘汰旧日志并同步清理 seenIds 防内存泄漏
      es.addEventListener("biz_log", (evt) => {
        if (activeEventSource !== es) return;
        try {
          const entry = JSON.parse((evt as MessageEvent<string>).data) as BizLogEntry;
          if (!entry || typeof entry.id !== "string") return;
          if (seenIds.has(entry.id) || clearedIds.has(entry.id)) return;
          seenIds.add(entry.id);
          if (entry.voice) {
            useVoiceStore.getState().handleIncomingLog(entry);
          }
          set((state) => {
            const next = [...state.entries, entry];
            if (next.length > MAX_IN_MEMORY_LOGS) {
              const removed = next.splice(0, next.length - MAX_IN_MEMORY_LOGS);
              for (const item of removed) seenIds.delete(item.id);
            }
            return { entries: next };
          });
        } catch {
          // 忽略格式异常的 SSE 消息
        }
      });

      // 3.1) 复用同一条 SSE 连接消费后处理状态机全量快照与增量跃迁事件（不污染业务日志框）
      es.addEventListener("rule_state_snapshot", (evt) => {
        if (activeEventSource !== es) return;
        try {
          const items = JSON.parse((evt as MessageEvent<string>).data) as RuleStateSnapshot[];
          if (Array.isArray(items)) {
            useRuleStateStore.getState().replaceAll(items);
          }
        } catch {
          // 忽略格式异常的状态机快照
        }
      });

      es.addEventListener("rule_state", (evt) => {
        if (activeEventSource !== es) return;
        try {
          const snap = JSON.parse((evt as MessageEvent<string>).data) as RuleStateSnapshot;
          if (snap && typeof snap.state_key === "string") {
            useRuleStateStore.getState().upsert(snap);
          }
        } catch {
          // 忽略格式异常的状态机事件
        }
      });

      // 4) 断连处理：浏览器自动重试时保持 connecting；若进入 CLOSED 状态则主动指数退避重建连接，连续快速失败（如鉴权拒绝）后停止空转
      es.onerror = () => {
        if (activeEventSource !== es) return;
        set({ sseStatus: "connecting" });
        if (es.readyState === EventSource.CLOSED) {
          es.close();
          activeEventSource = null;
          if (Date.now() - lastOpenAt < FAST_FAILURE_WINDOW_MS) {
            consecutiveFastFailures += 1;
          } else {
            consecutiveFastFailures = 0;
          }
          if (consecutiveFastFailures >= MAX_CONSECUTIVE_FAST_FAILURES) {
            activeRawSseUrl = null;
            set({ sseStatus: "disconnected", connectedUrl: null });
            return;
          }
          if (reconnectTimer === null) {
            const delayMs = Math.min(30_000, 1000 * 2 ** reconnectAttempt);
            reconnectAttempt += 1;
            reconnectTimer = globalThis.setTimeout(() => {
              reconnectTimer = null;
              if (get().connectedUrl !== null && lastApiBaseUrl === normalizedBaseUrl) {
                openEventSource();
              }
            }, delayMs);
          }
        }
      };
    };

    openEventSource();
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
      for (const entry of get().entries) {
        recordClearedId(entry.id);
      }
      seenIds.clear();
      set({ entries: [] });
      return;
    }
    set((state) => {
      const kept: BizLogEntry[] = [];
      for (const entry of state.entries) {
        if (entry.stream_id === streamId) {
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
