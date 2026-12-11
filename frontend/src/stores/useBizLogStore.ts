import { create } from "zustand";
import { buildBizLogSseUrl } from "../sdk/api";
import type { BizLogEntry, RuleStateSnapshot } from "../types";
import { useRuleStateStore } from "./useRuleStateStore";
import { useVoiceStore } from "./useVoiceStore";

export type SseStatus = "disconnected" | "connecting" | "connected";

const MAX_IN_MEMORY_LOGS = 500;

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
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let reconnectAttempt = 0;
let lastApiBaseUrl: string | null = null;
const seenIds = new Set<string>();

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
    const url = buildBizLogSseUrl(apiBaseUrl, 150);
    // 1) 幂等复用：目标地址未变且连接已存在时直接返回，防止多处挂载重复建连
    if (activeEventSource && get().connectedUrl === url) {
      return;
    }

    const isServerSwitch = lastApiBaseUrl !== null && lastApiBaseUrl !== apiBaseUrl;
    lastApiBaseUrl = apiBaseUrl;

    // 2) 切换后端地址前先关闭旧连接；若服务器地址发生切换则同步清空旧日志条目与状态机快照，
    //    否则从保留条目重建 seenIds 防止同源重连补发 150 条重复日志
    get().disconnect();
    if (isServerSwitch) {
      set({ entries: [] });
      useRuleStateStore.getState().clear();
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

      // 每次建连/退避重连时重新拼接 SSE URL，确保能携带最新 apiToken
      const currentUrl = buildBizLogSseUrl(apiBaseUrl, 150);
      set({ sseStatus: "connecting", connectedUrl: currentUrl });
      const es = new EventSource(currentUrl);
      activeEventSource = es;

      es.onopen = () => {
        if (activeEventSource !== es) return;
        reconnectAttempt = 0;
        set({ sseStatus: "connected" });
      };

      // 3) 消费 biz_log 事件：按 entry.id 内存去重，超出上限时按 FIFO 淘汰旧日志并同步清理 seenIds 防内存泄漏
      es.addEventListener("biz_log", (evt) => {
        if (activeEventSource !== es) return;
        try {
          const entry = JSON.parse((evt as MessageEvent<string>).data) as BizLogEntry;
          if (seenIds.has(entry.id)) return;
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

      // 4) 断连处理：浏览器自动重试时保持 connecting；若进入 CLOSED 状态则主动指数退避重建连接
      es.onerror = () => {
        if (activeEventSource !== es) return;
        set({ sseStatus: "connecting" });
        if (es.readyState === EventSource.CLOSED) {
          es.close();
          activeEventSource = null;
          if (reconnectTimer === null) {
            const delayMs = Math.min(30_000, 1000 * 2 ** reconnectAttempt);
            reconnectAttempt += 1;
            reconnectTimer = globalThis.setTimeout(() => {
              reconnectTimer = null;
              if (get().connectedUrl !== null && lastApiBaseUrl === apiBaseUrl) {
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
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    seenIds.clear();
    set({ sseStatus: "disconnected", connectedUrl: null });
  },

  // 全量清空或按单路 streamId 清理时，同步从 seenIds 移除对应条目 ID，避免后续事件被误去重
  clear: (streamId) => {
    if (!streamId) {
      seenIds.clear();
      set({ entries: [] });
      return;
    }
    set((state) => {
      const kept: BizLogEntry[] = [];
      for (const entry of state.entries) {
        if (entry.stream_id === streamId) {
          seenIds.delete(entry.id);
        } else {
          kept.push(entry);
        }
      }
      return { entries: kept };
    });
  },
}));
