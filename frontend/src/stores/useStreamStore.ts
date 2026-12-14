import { create } from "zustand";
import {
  DEFAULT_API_BASE_URL,
  fetchStreams,
  restartStream,
  setApiClientToken,
  stopStream,
} from "../sdk/api";
import type { StreamSummary } from "../types";

const STORAGE_KEY = "cv_stream_base_api_url";
const TOKEN_STORAGE_KEY = "cv_stream_base_api_token";

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // 忽略本地存储写入异常
  }
}

interface StreamStoreState {
  apiBaseUrl: string;
  apiToken: string;
  streams: StreamSummary[];
  activeStreamId: string | null;
  loading: boolean;
  initialized: boolean;
  error: string | null;
  setApiBaseUrl: (url: string) => void;
  setApiToken: (token: string) => void;
  setActiveStreamId: (streamId: string | null) => void;
  refreshStreams: () => Promise<void>;
  restart: (streamId: string) => Promise<void>;
  stop: (streamId: string) => Promise<void>;
}

const initialToken = readStorage(TOKEN_STORAGE_KEY)?.trim() ?? "";
setApiClientToken(initialToken);
let refreshGen = 0;
let activeRefreshController: AbortController | null = null;

export const useStreamStore = create<StreamStoreState>((set, get) => ({
  apiBaseUrl: readStorage(STORAGE_KEY) ?? DEFAULT_API_BASE_URL,
  apiToken: initialToken,
  streams: [],
  activeStreamId: null,
  loading: false,
  initialized: false,
  error: null,

  // 规范化并持久化后端 API 地址（保留空字符串以支持同源部署），随后立即刷新流列表以验证连通性
  setApiBaseUrl: (url) => {
    const clean = url.trim().replace(/\/+$/, "");
    const changed = clean !== get().apiBaseUrl.trim().replace(/\/+$/, "");
    writeStorage(STORAGE_KEY, clean);
    set(
      changed
        ? { apiBaseUrl: clean, streams: [], activeStreamId: null, error: null }
        : { apiBaseUrl: clean },
    );
    void get().refreshStreams();
  },

  setApiToken: (token) => {
    const clean = token.trim();
    setApiClientToken(clean);
    writeStorage(TOKEN_STORAGE_KEY, clean);
    set({ apiToken: clean });
  },

  setActiveStreamId: (streamId) => set({ activeStreamId: streamId }),

  refreshStreams: async () => {
    const gen = ++refreshGen;
    activeRefreshController?.abort();
    const controller = new AbortController();
    activeRefreshController = controller;
    set({ loading: true });
    try {
      const items = await fetchStreams(get().apiBaseUrl, controller.signal);
      if (gen !== refreshGen) return;
      // 在 await 后读取最新 activeStreamId，避免并发切换焦点被旧请求覆盖
      const latestActive = get().activeStreamId;
      const nextActive =
        latestActive && items.some((s) => s.stream_id === latestActive)
          ? latestActive
          : (items[0]?.stream_id ?? null);
      set({
        streams: items,
        activeStreamId: nextActive,
        error: null,
        loading: false,
        initialized: true,
      });
    } catch (err) {
      if (gen !== refreshGen || controller.signal.aborted) return;
      set({
        error: err instanceof Error ? err.message : String(err),
        loading: false,
        initialized: true,
      });
    } finally {
      if (activeRefreshController === controller) activeRefreshController = null;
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
