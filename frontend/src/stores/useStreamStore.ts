import { create } from "zustand";
import { DEFAULT_API_BASE_URL, fetchStreams, restartStream, stopStream } from "../sdk/api";
import type { StreamSummary } from "../types";

const STORAGE_KEY = "cv_stream_base_api_url";

// 优先恢复用户上次保存的后端地址；隐私模式或存储受限时静默回退默认地址
function getInitialApiUrl(): string {
  try {
    return window.localStorage.getItem(STORAGE_KEY) || DEFAULT_API_BASE_URL;
  } catch {
    return DEFAULT_API_BASE_URL;
  }
}

interface StreamStoreState {
  apiBaseUrl: string;
  streams: StreamSummary[];
  activeStreamId: string | null;
  loading: boolean;
  error: string | null;
  setApiBaseUrl: (url: string) => void;
  setActiveStreamId: (streamId: string | null) => void;
  refreshStreams: () => Promise<void>;
  restart: (streamId: string) => Promise<void>;
  stop: (streamId: string) => Promise<void>;
}

export const useStreamStore = create<StreamStoreState>((set, get) => ({
  apiBaseUrl: getInitialApiUrl(),
  streams: [],
  activeStreamId: null,
  loading: false,
  error: null,

  // 1) 规范化并持久化后端 API 地址，随后立即刷新流列表以验证连通性
  setApiBaseUrl: (url) => {
    const clean = url.trim().replace(/\/+$/, "") || DEFAULT_API_BASE_URL;
    try {
      window.localStorage.setItem(STORAGE_KEY, clean);
    } catch {
      // 忽略本地存储写入异常
    }
    set({ apiBaseUrl: clean });
    void get().refreshStreams();
  },

  setActiveStreamId: (streamId) => set({ activeStreamId: streamId }),

  refreshStreams: async () => {
    const { apiBaseUrl, activeStreamId } = get();
    set({ loading: true });
    try {
      // 1) 拉取后端最新流状态摘要列表
      const items = await fetchStreams(apiBaseUrl);
      // 2) 保持焦点连续性：当前选中流仍在列表中时保留，否则自动回落到第一路流
      const nextActive =
        activeStreamId && items.some((s) => s.stream_id === activeStreamId)
          ? activeStreamId
          : (items[0]?.stream_id ?? null);
      set({ streams: items, activeStreamId: nextActive, error: null, loading: false });
    } catch (err) {
      set({
        error: err instanceof Error ? err.message : String(err),
        loading: false,
      });
    }
  },

  // 控制指令下发后立即刷新列表，减少等待下一轮 3s 定时轮询的状态延迟
  restart: async (streamId) => {
    await restartStream(get().apiBaseUrl, streamId);
    await get().refreshStreams();
  },

  stop: async (streamId) => {
    await stopStream(get().apiBaseUrl, streamId);
    await get().refreshStreams();
  },
}));
