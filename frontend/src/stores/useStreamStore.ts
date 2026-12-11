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

// 优先恢复用户上次保存的后端地址（允许空字符串表示同源相对路径）；隐私模式或存储受限时静默回退默认地址
function getInitialApiUrl(): string {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    return saved !== null ? saved : DEFAULT_API_BASE_URL;
  } catch {
    return DEFAULT_API_BASE_URL;
  }
}

function getInitialApiToken(): string {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY)?.trim() ?? "";
  } catch {
    return "";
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

const initialToken = getInitialApiToken();
setApiClientToken(initialToken);
let refreshGen = 0;
let activeRefreshController: AbortController | null = null;

export const useStreamStore = create<StreamStoreState>((set, get) => ({
  apiBaseUrl: getInitialApiUrl(),
  apiToken: initialToken,
  streams: [],
  activeStreamId: null,
  loading: false,
  initialized: false,
  error: null,

  // 1) 规范化并持久化后端 API 地址（保留空字符串以支持同源部署），随后立即刷新流列表以验证连通性
  setApiBaseUrl: (url) => {
    const clean = url.trim().replace(/\/+$/, "");
    const prev = get().apiBaseUrl.trim().replace(/\/+$/, "");
    try {
      window.localStorage.setItem(STORAGE_KEY, clean);
    } catch {
      // 忽略本地存储写入异常
    }
    if (clean !== prev) {
      set({ apiBaseUrl: clean, streams: [], activeStreamId: null, error: null });
    } else {
      set({ apiBaseUrl: clean });
    }
    void get().refreshStreams();
  },

  setApiToken: (token) => {
    const clean = token.trim();
    setApiClientToken(clean);
    try {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, clean);
    } catch {
      // 忽略本地存储写入异常
    }
    set({ apiToken: clean });
  },

  setActiveStreamId: (streamId) => set({ activeStreamId: streamId }),

  refreshStreams: async () => {
    const gen = ++refreshGen;
    activeRefreshController?.abort();
    const controller = new AbortController();
    activeRefreshController = controller;
    const { apiBaseUrl } = get();
    set({ loading: true });
    try {
      // 1) 拉取后端最新流状态摘要列表；若期间已有更新请求发出则丢弃过期响应
      const items = await fetchStreams(apiBaseUrl, controller.signal);
      if (gen !== refreshGen) return;
      // 2) 在 await 后读取最新 activeStreamId，避免并发切换焦点被旧请求覆盖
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
      if (activeRefreshController === controller) {
        activeRefreshController = null;
      }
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
