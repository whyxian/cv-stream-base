import { create } from "zustand";
import { buildBizLogSseUrl } from "../sdk/api";
import type { BizLogEntry } from "../types";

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

let activeEventSource: EventSource | null = null;
const seenIds = new Set<string>();

export const useBizLogStore = create<BizLogStoreState>((set, get) => ({
  entries: [],
  sseStatus: "disconnected",
  connectedUrl: null,

  connect: (apiBaseUrl) => {
    const url = buildBizLogSseUrl(apiBaseUrl, 150);
    if (activeEventSource && get().connectedUrl === url) {
      return;
    }
    get().disconnect();

    set({ sseStatus: "connecting", connectedUrl: url });
    const es = new EventSource(url);
    activeEventSource = es;

    es.onopen = () => {
      set({ sseStatus: "connected" });
    };

    es.addEventListener("biz_log", (evt) => {
      try {
        const entry = JSON.parse((evt as MessageEvent<string>).data) as BizLogEntry;
        if (seenIds.has(entry.id)) return;
        seenIds.add(entry.id);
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

    es.onerror = () => {
      // 浏览器原生 EventSource 会自动重连，这里仅切至连接中状态
      set({ sseStatus: "connecting" });
    };
  },

  disconnect: () => {
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    set({ sseStatus: "disconnected", connectedUrl: null });
  },

  clear: (streamId) => {
    if (!streamId) {
      seenIds.clear();
      set({ entries: [] });
      return;
    }
    set((state) => ({
      entries: state.entries.filter((e) => e.stream_id !== streamId),
    }));
  },
}));
