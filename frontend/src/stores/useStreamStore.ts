import { create } from "zustand";
import { DEFAULT_API_BASE_URL, fetchStreams, restartStream, stopStream } from "../sdk/api";
import type { StreamSummary } from "../types";

const STORAGE_KEY = "cv_stream_base_api_url";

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
      const items = await fetchStreams(apiBaseUrl);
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

  restart: async (streamId) => {
    await restartStream(get().apiBaseUrl, streamId);
    await get().refreshStreams();
  },

  stop: async (streamId) => {
    await stopStream(get().apiBaseUrl, streamId);
    await get().refreshStreams();
  },
}));
