import { create } from "zustand";
import { buildBizLogSseUrl } from "../sdk/api";
import type { BizLogEntry } from "../types";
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

// 全局仅维护一条 SSE 长连接与内存去重集，放在 Store 外部避免非视图状态变更触发 React 重渲染
let activeEventSource: EventSource | null = null;
const seenIds = new Set<string>();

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
    // 2) 切换后端地址前先关闭旧连接，再建立新 EventSource（建连时由后端补发最近 150 条）
    get().disconnect();

    set({ sseStatus: "connecting", connectedUrl: url });
    const es = new EventSource(url);
    activeEventSource = es;

    es.onopen = () => {
      set({ sseStatus: "connected" });
    };

    // 3) 消费 biz_log 事件：按 entry.id 内存去重，超出上限时按 FIFO 淘汰旧日志并同步清理 seenIds 防内存泄漏
    es.addEventListener("biz_log", (evt) => {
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

    // 4) 断连后由浏览器原生 EventSource 自动重连，这里仅将状态切回 connecting 供 UI 展示
    es.onerror = () => {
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

  // 全量清空时同步重置 seenIds；按单路 streamId 清理时仅过滤展示数组，避免重连补发时旧日志回流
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
