import { getCurrentLocale, t, tDynamic } from "../i18n";
import type {
  BizLogEntry,
  BizLogLevel,
  InferenceServiceConfig,
  MultiStreamRuleConfig,
  RtspProbeResult,
  StreamItemConfig,
  StreamSummary,
  StreamsMeta,
} from "../types";

// 默认后端 API 基地址三级回退策略：
// 1) 优先使用构建时注入的 VITE_API_BASE_URL
// 2) 生产 Web 模式（http/https 且非 Vite dev）使用同源相对路径 ""，由 Nginx 反代 /api
// 3) 本地开发或 Electron 桌面端（file://）默认直连本机 8000 端口
export const DEFAULT_API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL !== undefined
    ? import.meta.env.VITE_API_BASE_URL
    : typeof window !== "undefined" &&
        window.location.protocol.startsWith("http") &&
        !import.meta.env.DEV
      ? ""
      : "http://127.0.0.1:8000";

const API_TOKEN_STORAGE_KEY = "cv_stream_base_api_token";
const DEFAULT_REQUEST_TIMEOUT_MS = 15_000;
const DOWNLOAD_REQUEST_TIMEOUT_MS = 120_000;
let memoryApiToken: string | null = null;

export function setApiClientToken(token: string): void {
  memoryApiToken = token.trim();
}

export function getApiToken(): string {
  if (memoryApiToken !== null) return memoryApiToken;
  if (typeof window === "undefined") return "";
  try {
    return window.localStorage.getItem(API_TOKEN_STORAGE_KEY)?.trim() ?? "";
  } catch {
    return "";
  }
}

function normalizeBase(baseUrl: string): string {
  return baseUrl.replace(/\/+$/, "");
}

/**
 * 为 fetch 请求附加默认超时控制，并可选合并调用方传入的 AbortSignal。
 */
function withTimeoutSignal(
  externalSignal?: AbortSignal,
  timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
): { signal: AbortSignal; cleanup: () => void } {
  const controller = new AbortController();
  let timerId: ReturnType<typeof globalThis.setTimeout> | null = null;
  let onTimeoutAbort: (() => void) | null = null;
  let onExternalAbort: (() => void) | null = null;
  let timeoutSignal: AbortSignal | null = null;

  if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    timeoutSignal = AbortSignal.timeout(timeoutMs);
    if (!externalSignal) {
      return { signal: timeoutSignal, cleanup: () => {} };
    }
    if (typeof AbortSignal.any === "function") {
      return { signal: AbortSignal.any([externalSignal, timeoutSignal]), cleanup: () => {} };
    }
    onTimeoutAbort = () => controller.abort(timeoutSignal?.reason);
    timeoutSignal.addEventListener("abort", onTimeoutAbort, { once: true });
  } else {
    timerId = globalThis.setTimeout(() => {
      controller.abort(new DOMException("The operation timed out.", "TimeoutError"));
    }, timeoutMs);
  }

  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort(externalSignal.reason);
    } else {
      onExternalAbort = () => controller.abort(externalSignal.reason);
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const cleanup = () => {
    if (timerId !== null) {
      globalThis.clearTimeout(timerId);
      timerId = null;
    }
    if (timeoutSignal && onTimeoutAbort) {
      timeoutSignal.removeEventListener("abort", onTimeoutAbort);
    }
    if (externalSignal && onExternalAbort) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  };

  return { signal: controller.signal, cleanup };
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
): Promise<Response> {
  const { signal, cleanup } = withTimeoutSignal(init.signal ?? undefined, timeoutMs);
  try {
    return await fetch(url, { ...init, signal });
  } finally {
    cleanup();
  }
}

// 统一构造带 Accept-Language 与可选 X-API-Key 的请求头，确保后端路由报错与鉴权自动跟随前端状态
function apiHeaders(extra?: Record<string, string>): Record<string, string> {
  const token = getApiToken();
  return {
    "Accept-Language": getCurrentLocale(),
    ...(token ? { "X-API-Key": token } : {}),
    ...extra,
  };
}

// 统一解析 FastAPI 错误体（兼容 detail 为字符串或校验错误数组），非 JSON 时退回 HTTP 状态码
async function parseError(res: Response, fallback: string): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
    if (body.detail) return JSON.stringify(body.detail);
  } catch {
    // 忽略非 JSON 错误体
  }
  return `${fallback} (HTTP ${res.status})`;
}

// --- 视频流状态查询与全量配置 CRUD ---

export async function fetchStreams(
  baseUrl: string,
  signal?: AbortSignal,
): Promise<StreamSummary[]> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams`, {
    headers: apiHeaders(),
    signal,
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.fetch_streams_failed")));
  }
  const data = (await res.json()) as { items: StreamSummary[] };
  return data.items ?? [];
}

export async function fetchStreamsMeta(baseUrl: string): Promise<StreamsMeta> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams/meta`, {
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.fetch_meta_failed")));
  }
  return (await res.json()) as StreamsMeta;
}

export async function fetchStreamConfig(
  baseUrl: string,
  streamId: string,
): Promise<StreamItemConfig> {
  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/config`,
    { headers: apiHeaders() },
  );
  if (!res.ok) {
    throw new Error(
      await parseError(res, t("ui.sdk.fetch_config_failed", { stream_id: streamId })),
    );
  }
  return (await res.json()) as StreamItemConfig;
}

export async function createStreamConfig(
  baseUrl: string,
  config: StreamItemConfig,
): Promise<StreamSummary> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams`, {
    method: "POST",
    headers: apiHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(config),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.create_stream_failed")));
  }
  const data = (await res.json()) as { item: StreamSummary };
  return data.item;
}

export async function updateStreamConfig(
  baseUrl: string,
  streamId: string,
  config: StreamItemConfig,
): Promise<StreamSummary> {
  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}`,
    {
      method: "PUT",
      headers: apiHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(config),
    },
  );
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.update_stream_failed")));
  }
  const data = (await res.json()) as { item: StreamSummary };
  return data.item;
}

export async function deleteStreamConfig(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}`,
    {
      method: "DELETE",
      headers: apiHeaders(),
    },
  );
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.delete_stream_failed")));
  }
}

// --- RTSP 探测与配置批量导入/导出 ---

export async function probeRtsp(
  baseUrl: string,
  payload: {
    rtsp_url: string;
    transport?: "tcp" | "udp";
    timeout_sec?: number;
    stream_id?: string;
  },
): Promise<RtspProbeResult> {
  const timeoutMs = Math.max(15_000, (payload.timeout_sec ?? 5) * 1000 + 5_000);
  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/streams/probe`,
    {
      method: "POST",
      headers: apiHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    },
    timeoutMs,
  );
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.probe_failed")));
  }
  return (await res.json()) as RtspProbeResult;
}

/** 兼容旧调用方的别名导出，后续统一收敛为 probeRtsp */
export const probeRtspStream = probeRtsp;

export async function exportStreamConfigs(baseUrl: string): Promise<StreamItemConfig[]> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams/export`, {
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.export_failed")));
  }
  const data = (await res.json()) as { items: StreamItemConfig[] };
  return data.items ?? [];
}

export async function importStreamConfigs(
  baseUrl: string,
  items: StreamItemConfig[],
  replace = false,
): Promise<{ imported: number; stream_ids: string[] }> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams/import`, {
    method: "POST",
    headers: apiHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ items, replace }),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.import_failed")));
  }
  return (await res.json()) as { imported: number; stream_ids: string[] };
}

// --- 推理服务实例配置读写与零中断热重载 ---

export async function fetchInferenceServices(baseUrl: string): Promise<InferenceServiceConfig[]> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams/services`, {
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.fetch_services_failed")));
  }
  const data = (await res.json()) as { items: InferenceServiceConfig[] };
  return data.items ?? [];
}

export async function saveInferenceServices(
  baseUrl: string,
  items: InferenceServiceConfig[],
): Promise<InferenceServiceConfig[]> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams/services`, {
    method: "PUT",
    headers: apiHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ items }),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.save_services_failed")));
  }
  const data = (await res.json()) as { items: InferenceServiceConfig[] };
  return data.items ?? [];
}

// --- 跨摄像头联合规则配置读写与热重载 ---

export async function fetchMultiStreamRules(baseUrl: string): Promise<MultiStreamRuleConfig[]> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams/rules/multi`, {
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.fetch_multi_rules_failed")));
  }
  const data = (await res.json()) as { items: MultiStreamRuleConfig[] };
  return data.items ?? [];
}

export async function saveMultiStreamRules(
  baseUrl: string,
  items: MultiStreamRuleConfig[],
): Promise<MultiStreamRuleConfig[]> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/streams/rules/multi`, {
    method: "PUT",
    headers: apiHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ items }),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.save_multi_rules_failed")));
  }
  const data = (await res.json()) as { items: MultiStreamRuleConfig[] };
  return data.items ?? [];
}

// --- 单路视频流运行时控制（重启 / 停止） ---

export async function restartStream(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/restart`,
    { method: "POST", headers: apiHeaders() },
  );
  if (!res.ok) {
    throw new Error(
      await parseError(
        res,
        tDynamic(
          "ui.sdk.restart_stream_failed",
          { stream_id: streamId },
          t("ui.sdk.update_stream_failed"),
        ),
      ),
    );
  }
}

export async function stopStream(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/stop`,
    { method: "POST", headers: apiHeaders() },
  );
  if (!res.ok) {
    throw new Error(
      await parseError(
        res,
        tDynamic(
          "ui.sdk.stop_stream_failed",
          { stream_id: streamId },
          t("ui.sdk.update_stream_failed"),
        ),
      ),
    );
  }
}

// --- 鉴权校验 ---

export async function verifyAuth(
  baseUrl: string,
  tokenOverride?: string,
): Promise<{ ok: boolean }> {
  const headers: Record<string, string> = {
    "Accept-Language": getCurrentLocale(),
  };
  const token = tokenOverride !== undefined ? tokenOverride.trim() : getApiToken();
  if (token) {
    headers["X-API-Key"] = token;
  }
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/auth/verify`, {
    method: "GET",
    headers,
  });
  if (!res.ok) {
    throw new Error(
      await parseError(
        res,
        tDynamic("ui.sdk.verify_auth_failed", undefined, t("ui.sdk.fetch_streams_failed")),
      ),
    );
  }
  return (await res.json()) as { ok: boolean };
}

// --- 业务日志 SSE 实时流与历史复盘查询 ---

export function buildBizLogSseUrl(baseUrl: string, replay = 150): string {
  const qs = new URLSearchParams({ replay: String(replay) });
  const token = getApiToken();
  if (token) qs.set("token", token);
  return `${normalizeBase(baseUrl)}/api/logs/biz/stream?${qs.toString()}`;
}

export async function fetchBizLogDates(baseUrl: string, signal?: AbortSignal): Promise<string[]> {
  const res = await fetchWithTimeout(`${normalizeBase(baseUrl)}/api/logs/biz/dates`, {
    headers: apiHeaders(),
    signal,
  });
  if (!res.ok) {
    throw new Error(
      await parseError(
        res,
        tDynamic("ui.sdk.fetch_biz_log_dates_failed", undefined, t("ui.sdk.fetch_streams_failed")),
      ),
    );
  }
  const data = (await res.json()) as { dates: string[] };
  return data.dates ?? [];
}

export async function fetchBizLogHistory(
  baseUrl: string,
  params: {
    date: string;
    streamId?: string;
    level?: BizLogLevel | "";
    keyword?: string;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<BizLogEntry[]> {
  // 仅拼接非空筛选条件，避免向后端传递空参数导致误过滤
  const qs = new URLSearchParams({ date: params.date });
  if (params.streamId) qs.set("stream_id", params.streamId);
  if (params.level) qs.set("level", params.level);
  if (params.keyword) qs.set("keyword", params.keyword);
  if (params.limit) qs.set("limit", String(params.limit));

  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/logs/biz/history?${qs.toString()}`,
    {
      headers: apiHeaders(),
      signal,
    },
  );
  if (!res.ok) {
    throw new Error(
      await parseError(
        res,
        tDynamic(
          "ui.sdk.fetch_biz_log_history_failed",
          undefined,
          t("ui.sdk.fetch_streams_failed"),
        ),
      ),
    );
  }
  const data = (await res.json()) as { items: BizLogEntry[] };
  return data.items ?? [];
}

/**
 * 通过 fetch + X-API-Key 请求下载业务日志文件并触发浏览器 Blob 保存，避免在 URL 中泄露 ?token=。
 */
export async function downloadBizLogFile(
  baseUrl: string,
  date: string,
  format?: "log" | "jsonl",
): Promise<void> {
  const qs = new URLSearchParams({ date });
  if (format) qs.set("format", format);
  const res = await fetchWithTimeout(
    `${normalizeBase(baseUrl)}/api/logs/biz/download?${qs.toString()}`,
    {
      headers: apiHeaders(),
    },
    DOWNLOAD_REQUEST_TIMEOUT_MS,
  );
  if (!res.ok) {
    throw new Error(
      await parseError(
        res,
        tDynamic("ui.sdk.download_biz_log_failed", undefined, t("ui.sdk.export_failed")),
      ),
    );
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  const safeDate = date.replace(/[/\\?%*:|"<>]/g, "_");
  link.href = url;
  link.download = `biz-${safeDate}.${format ?? "log"}`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  globalThis.setTimeout(() => URL.revokeObjectURL(url), 5000);
}

/** @deprecated 仅作过渡兼容，请改用 downloadBizLogFile（避免在 URL 中携带凭据） */
export function buildBizLogDownloadUrl(baseUrl: string, date: string): string {
  const qs = new URLSearchParams({ date });
  return `${normalizeBase(baseUrl)}/api/logs/biz/download?${qs.toString()}`;
}
