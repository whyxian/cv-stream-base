import { getCurrentLocale, t, tDynamic } from "../i18n";
import type {
  ApiEnvelope,
  BizLogEntry,
  BizLogLevel,
  InferenceServiceConfig,
  MultiStreamRuleConfig,
  RtspProbeResult,
  StationShiftsConfig,
  StatsEventItem,
  StatsSummaryData,
  StreamItemConfig,
  StreamSummary,
  StreamsMeta,
} from "../types";

// 默认后端 API 基地址三级回退：VITE_API_BASE_URL > 生产 Web 同源 "" > 本地/Electron 直连 8000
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

const normalizeBase = (baseUrl: string): string => baseUrl.replace(/\/+$/, "");

function withTimeoutSignal(
  externalSignal?: AbortSignal,
  timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
): { signal: AbortSignal; cleanup: () => void } {
  const timeoutSignal =
    typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
      ? AbortSignal.timeout(timeoutMs)
      : null;
  if (timeoutSignal && !externalSignal) return { signal: timeoutSignal, cleanup: () => {} };
  if (timeoutSignal && externalSignal && typeof AbortSignal.any === "function") {
    return { signal: AbortSignal.any([externalSignal, timeoutSignal]), cleanup: () => {} };
  }

  const controller = new AbortController();
  const cleanups: Array<() => void> = [];
  const bind = (sig: AbortSignal) => {
    if (sig.aborted) return controller.abort(sig.reason);
    const onAbort = () => controller.abort(sig.reason);
    sig.addEventListener("abort", onAbort, { once: true });
    cleanups.push(() => sig.removeEventListener("abort", onAbort));
  };
  if (timeoutSignal) bind(timeoutSignal);
  else {
    const id = globalThis.setTimeout(
      () => controller.abort(new DOMException("The operation timed out.", "TimeoutError")),
      timeoutMs,
    );
    cleanups.push(() => globalThis.clearTimeout(id));
  }
  if (externalSignal) bind(externalSignal);
  return {
    signal: controller.signal,
    cleanup: () => {
      for (const fn of cleanups) fn();
    },
  };
}

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly traceId?: string;
  readonly data?: unknown;

  constructor(message: string, code: string, status: number, traceId?: string, data?: unknown) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.traceId = traceId;
    this.data = data;
  }
}

// 统一解析后端错误信封 { code, message, data }（兼容旧 detail 或非 JSON 网关错误）
async function parseError(res: Response, fallback: string): Promise<ApiError> {
  try {
    const body = (await res.json()) as {
      code?: unknown;
      message?: unknown;
      detail?: unknown;
      data?: { trace_id?: unknown } | null;
    };
    const code = typeof body.code === "string" && body.code ? body.code : `HTTP_${res.status}`;
    const traceId = typeof body.data?.trace_id === "string" ? body.data.trace_id : undefined;
    if (typeof body.message === "string" && body.message) {
      return new ApiError(body.message, code, res.status, traceId, body.data);
    }
    if (typeof body.detail === "string" && body.detail) {
      return new ApiError(body.detail, code, res.status, traceId, body.data);
    }
    if (body.detail) {
      return new ApiError(JSON.stringify(body.detail), code, res.status, traceId, body.data);
    }
  } catch {
    // 忽略非 JSON 错误体
  }
  return new ApiError(`${fallback} (HTTP ${res.status})`, `HTTP_${res.status}`, res.status);
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  timeoutMs?: number;
  tokenOverride?: string;
}

async function requestResponse(
  baseUrl: string,
  path: string,
  fallbackError: string,
  opts: RequestOptions = {},
): Promise<Response> {
  const hasBody = opts.body !== undefined;
  const token = opts.tokenOverride !== undefined ? opts.tokenOverride.trim() : getApiToken();
  const { signal, cleanup } = withTimeoutSignal(opts.signal, opts.timeoutMs);
  try {
    const res = await fetch(`${normalizeBase(baseUrl)}${path}`, {
      method: opts.method,
      headers: {
        "Accept-Language": getCurrentLocale(),
        ...(token ? { "X-API-Key": token } : {}),
        ...(hasBody ? { "Content-Type": "application/json" } : {}),
        ...opts.headers,
      },
      ...(hasBody ? { body: JSON.stringify(opts.body) } : {}),
      signal,
    });
    if (!res.ok) throw await parseError(res, fallbackError);
    return res;
  } finally {
    cleanup();
  }
}

async function requestJson<T>(
  baseUrl: string,
  path: string,
  fallbackError: string,
  opts?: RequestOptions,
): Promise<T> {
  const res = await requestResponse(baseUrl, path, fallbackError, opts);
  const envelope = (await res.json()) as ApiEnvelope<T>;
  if (typeof envelope?.code === "string" && envelope.code !== "OK") {
    const traceId =
      envelope.data && typeof envelope.data === "object" && "trace_id" in envelope.data
        ? String((envelope.data as { trace_id?: unknown }).trace_id ?? "")
        : undefined;
    throw new ApiError(
      envelope.message || fallbackError,
      envelope.code,
      res.status,
      traceId || undefined,
      envelope.data,
    );
  }
  return envelope.data;
}

async function requestItems<T>(
  baseUrl: string,
  path: string,
  fallbackError: string,
  opts?: RequestOptions,
): Promise<T[]> {
  return (await requestJson<{ items?: T[] }>(baseUrl, path, fallbackError, opts)).items ?? [];
}

async function requestItem<T>(
  baseUrl: string,
  path: string,
  fallbackError: string,
  opts?: RequestOptions,
): Promise<T> {
  return (await requestJson<{ item: T }>(baseUrl, path, fallbackError, opts)).item;
}

const dyn = (key: string, fb: Parameters<typeof t>[0], params?: Record<string, string | number>) =>
  tDynamic(key, params, t(fb));

// --- 视频流状态查询与全量配置 CRUD ---

export const fetchStreams = (baseUrl: string, signal?: AbortSignal): Promise<StreamSummary[]> =>
  requestItems<StreamSummary>(baseUrl, "/api/streams", t("ui.sdk.fetch_streams_failed"), {
    signal,
  });

export const fetchStreamsMeta = (baseUrl: string): Promise<StreamsMeta> =>
  requestJson<StreamsMeta>(baseUrl, "/api/streams/meta", t("ui.sdk.fetch_meta_failed"));

export const fetchStreamConfig = (baseUrl: string, streamId: string): Promise<StreamItemConfig> =>
  requestJson<StreamItemConfig>(
    baseUrl,
    `/api/streams/${encodeURIComponent(streamId)}/config`,
    t("ui.sdk.fetch_config_failed", { stream_id: streamId }),
  );

export const createStreamConfig = (
  baseUrl: string,
  config: StreamItemConfig,
): Promise<StreamSummary> =>
  requestItem<StreamSummary>(baseUrl, "/api/streams", t("ui.sdk.create_stream_failed"), {
    method: "POST",
    body: config,
  });

export const updateStreamConfig = (
  baseUrl: string,
  streamId: string,
  config: StreamItemConfig,
): Promise<StreamSummary> =>
  requestItem<StreamSummary>(
    baseUrl,
    `/api/streams/${encodeURIComponent(streamId)}`,
    t("ui.sdk.update_stream_failed"),
    { method: "PUT", body: config },
  );

export async function deleteStreamConfig(baseUrl: string, streamId: string): Promise<void> {
  await requestResponse(
    baseUrl,
    `/api/streams/${encodeURIComponent(streamId)}`,
    t("ui.sdk.delete_stream_failed"),
    { method: "DELETE" },
  );
}

// --- RTSP 探测与配置批量导入/导出 ---

export const probeRtsp = (
  baseUrl: string,
  payload: {
    rtsp_url: string;
    transport?: "tcp" | "udp";
    timeout_sec?: number;
    stream_id?: string;
  },
): Promise<RtspProbeResult> =>
  requestJson<RtspProbeResult>(baseUrl, "/api/streams/probe", t("ui.sdk.probe_failed"), {
    method: "POST",
    body: payload,
    timeoutMs: Math.max(15_000, (payload.timeout_sec ?? 5) * 1000 + 5_000),
  });

/** 兼容旧调用方的别名导出，后续统一收敛为 probeRtsp */
export const probeRtspStream = probeRtsp;

export const exportStreamConfigs = (baseUrl: string): Promise<StreamItemConfig[]> =>
  requestItems<StreamItemConfig>(baseUrl, "/api/streams/export", t("ui.sdk.export_failed"));

export const importStreamConfigs = (
  baseUrl: string,
  items: StreamItemConfig[],
  replace = false,
): Promise<{ imported: number; stream_ids: string[] }> =>
  requestJson(baseUrl, "/api/streams/import", t("ui.sdk.import_failed"), {
    method: "POST",
    body: { items, replace },
  });

// --- 推理服务实例与跨摄像头联合规则配置读写 ---

export const fetchInferenceServices = (baseUrl: string): Promise<InferenceServiceConfig[]> =>
  requestItems(baseUrl, "/api/streams/services", t("ui.sdk.fetch_services_failed"));

export const saveInferenceServices = (
  baseUrl: string,
  items: InferenceServiceConfig[],
): Promise<InferenceServiceConfig[]> =>
  requestItems(baseUrl, "/api/streams/services", t("ui.sdk.save_services_failed"), {
    method: "PUT",
    body: { items },
  });

export const fetchMultiStreamRules = (baseUrl: string): Promise<MultiStreamRuleConfig[]> =>
  requestItems(baseUrl, "/api/streams/rules/multi", t("ui.sdk.fetch_multi_rules_failed"));

export const saveMultiStreamRules = (
  baseUrl: string,
  items: MultiStreamRuleConfig[],
): Promise<MultiStreamRuleConfig[]> =>
  requestItems(baseUrl, "/api/streams/rules/multi", t("ui.sdk.save_multi_rules_failed"), {
    method: "PUT",
    body: { items },
  });

// --- 单路视频流运行时控制（重启 / 停止）与鉴权校验 ---

export async function restartStream(baseUrl: string, streamId: string): Promise<void> {
  await requestResponse(
    baseUrl,
    `/api/streams/${encodeURIComponent(streamId)}/restart`,
    dyn("ui.sdk.restart_stream_failed", "ui.sdk.update_stream_failed", { stream_id: streamId }),
    { method: "POST" },
  );
}

export async function stopStream(baseUrl: string, streamId: string): Promise<void> {
  await requestResponse(
    baseUrl,
    `/api/streams/${encodeURIComponent(streamId)}/stop`,
    dyn("ui.sdk.stop_stream_failed", "ui.sdk.update_stream_failed", { stream_id: streamId }),
    { method: "POST" },
  );
}

export const verifyAuth = (baseUrl: string, tokenOverride?: string): Promise<{ ok: boolean }> =>
  requestJson(
    baseUrl,
    "/api/auth/verify",
    dyn("ui.sdk.verify_auth_failed", "ui.sdk.fetch_streams_failed"),
    { method: "GET", tokenOverride },
  );

// --- 业务日志 SSE 实时流与历史复盘查询 ---

export function buildBizLogSseUrl(baseUrl: string, replay = 150): string {
  const qs = new URLSearchParams({ replay: String(replay) });
  const token = getApiToken();
  if (token) qs.set("token", token);
  return `${normalizeBase(baseUrl)}/api/logs/biz/stream?${qs.toString()}`;
}

export async function fetchBizLogDates(baseUrl: string, signal?: AbortSignal): Promise<string[]> {
  const data = await requestJson<{ dates: string[] }>(
    baseUrl,
    "/api/logs/biz/dates",
    dyn("ui.sdk.fetch_biz_log_dates_failed", "ui.sdk.fetch_streams_failed"),
    { signal },
  );
  return data.dates ?? [];
}

export function fetchBizLogHistory(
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
  const qs = new URLSearchParams({ date: params.date });
  if (params.streamId) qs.set("stream_id", params.streamId);
  if (params.level) qs.set("level", params.level);
  if (params.keyword) qs.set("keyword", params.keyword);
  if (params.limit) qs.set("limit", String(params.limit));
  return requestItems<BizLogEntry>(
    baseUrl,
    `/api/logs/biz/history?${qs.toString()}`,
    dyn("ui.sdk.fetch_biz_log_history_failed", "ui.sdk.fetch_streams_failed"),
    { signal },
  );
}

/** 通过 fetch + X-API-Key 请求下载业务日志文件并触发浏览器 Blob 保存，避免在 URL 中泄露 ?token=。 */
export async function downloadBizLogFile(
  baseUrl: string,
  date: string,
  format?: "log" | "jsonl",
): Promise<void> {
  const qs = new URLSearchParams({ date });
  if (format) qs.set("format", format);
  const res = await requestResponse(
    baseUrl,
    `/api/logs/biz/download?${qs.toString()}`,
    dyn("ui.sdk.download_biz_log_failed", "ui.sdk.export_failed"),
    { timeoutMs: DOWNLOAD_REQUEST_TIMEOUT_MS },
  );
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = `biz-${date.replace(/[/\\?%*:|"<>]/g, "_")}.${format ?? "log"}`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  globalThis.setTimeout(() => URL.revokeObjectURL(url), 5000);
}

/** @deprecated 仅作过渡兼容，请改用 downloadBizLogFile（避免在 URL 中携带凭据） */
export const buildBizLogDownloadUrl = (baseUrl: string, date: string): string =>
  `${normalizeBase(baseUrl)}/api/logs/biz/download?${new URLSearchParams({ date }).toString()}`;

export interface StatsQueryParams {
  startDate?: string;
  endDate?: string;
  stationId?: string;
  shiftId?: string;
  outcome?: "compliant" | "non_compliant" | "";
  limit?: number;
}

function buildStatsQueryString(params: StatsQueryParams): string {
  const qs = new URLSearchParams();
  if (params.startDate) qs.set("start_date", params.startDate);
  if (params.endDate) qs.set("end_date", params.endDate);
  if (params.stationId) qs.set("station_id", params.stationId);
  if (params.shiftId) qs.set("shift_id", params.shiftId);
  if (params.outcome) qs.set("outcome", params.outcome);
  if (params.limit) qs.set("limit", String(params.limit));
  return qs.toString();
}

export function fetchShiftConfigs(
  baseUrl: string,
  signal?: AbortSignal,
): Promise<StationShiftsConfig[]> {
  return requestItems<StationShiftsConfig>(
    baseUrl,
    "/api/stats/shifts",
    dyn("ui.stats.load_shifts_failed", "ui.sdk.fetch_streams_failed"),
    { signal },
  );
}

export function updateShiftConfigs(
  baseUrl: string,
  items: StationShiftsConfig[],
): Promise<StationShiftsConfig[]> {
  return requestItems<StationShiftsConfig>(
    baseUrl,
    "/api/stats/shifts",
    dyn("ui.stats.save_shifts_failed", "ui.stats.save_shifts_failed"),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items }),
    },
  );
}

export function fetchStatsSummary(
  baseUrl: string,
  params: StatsQueryParams,
  signal?: AbortSignal,
): Promise<StatsSummaryData> {
  const qs = buildStatsQueryString(params);
  const path = qs ? `/api/stats/summary?${qs}` : "/api/stats/summary";
  return requestJson<StatsSummaryData>(
    baseUrl,
    path,
    dyn("ui.stats.load_failed", "ui.sdk.fetch_streams_failed"),
    { signal },
  );
}

export function fetchStatsEvents(
  baseUrl: string,
  params: StatsQueryParams,
  signal?: AbortSignal,
): Promise<StatsEventItem[]> {
  const qs = buildStatsQueryString(params);
  const path = qs ? `/api/stats/events?${qs}` : "/api/stats/events";
  return requestItems<StatsEventItem>(
    baseUrl,
    path,
    dyn("ui.stats.load_events_failed", "ui.sdk.fetch_streams_failed"),
    { signal },
  );
}

export async function downloadStatsCsv(baseUrl: string, params: StatsQueryParams): Promise<void> {
  const qs = buildStatsQueryString(params);
  const path = qs ? `/api/stats/export.csv?${qs}` : "/api/stats/export.csv";
  const res = await requestResponse(
    baseUrl,
    path,
    dyn("ui.stats.export_failed", "ui.sdk.export_failed"),
    { timeoutMs: DOWNLOAD_REQUEST_TIMEOUT_MS },
  );
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = `station_stats_${params.startDate ?? "recent"}_${params.endDate ?? "today"}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  globalThis.setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export async function fetchEventSnapshotBlobUrl(
  baseUrl: string,
  eventId: string,
  signal?: AbortSignal,
): Promise<string> {
  const res = await requestResponse(
    baseUrl,
    `/api/stats/events/${encodeURIComponent(eventId)}/snapshot`,
    dyn("ui.stats.snapshot_failed", "ui.sdk.fetch_streams_failed"),
    { signal },
  );
  return URL.createObjectURL(await res.blob());
}
