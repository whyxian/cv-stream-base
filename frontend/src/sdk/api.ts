import { getCurrentLocale, t } from "../i18n";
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
let memoryApiToken: string | null = null;

export function setApiClientToken(token: string): void {
  memoryApiToken = token.trim();
}

export function getApiToken(): string {
  if (memoryApiToken !== null) return memoryApiToken;
  try {
    return window.localStorage.getItem(API_TOKEN_STORAGE_KEY)?.trim() ?? "";
  } catch {
    return "";
  }
}

function normalizeBase(baseUrl: string): string {
  return baseUrl.replace(/\/+$/, "");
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

export async function fetchStreams(baseUrl: string): Promise<StreamSummary[]> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams`, {
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.fetch_streams_failed")));
  }
  const data = (await res.json()) as { items: StreamSummary[] };
  return data.items ?? [];
}

export async function fetchStreamsMeta(baseUrl: string): Promise<StreamsMeta> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/meta`, {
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
  const res = await fetch(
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
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams`, {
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
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}`, {
    method: "PUT",
    headers: apiHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(config),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.update_stream_failed")));
  }
  const data = (await res.json()) as { item: StreamSummary };
  return data.item;
}

export async function deleteStreamConfig(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}`, {
    method: "DELETE",
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.delete_stream_failed")));
  }
}

// --- RTSP 探测与配置批量导入/导出 ---

export async function probeRtspStream(
  baseUrl: string,
  params: { rtsp_url: string; transport?: "tcp" | "udp"; timeout_sec?: number },
): Promise<RtspProbeResult> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/probe`, {
    method: "POST",
    headers: apiHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(params),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, t("ui.sdk.probe_failed")));
  }
  return (await res.json()) as RtspProbeResult;
}

export async function exportStreamConfigs(baseUrl: string): Promise<StreamItemConfig[]> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/export`, {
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
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/import`, {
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
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/services`, {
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
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/services`, {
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
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/rules/multi`, {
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
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/rules/multi`, {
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
  const res = await fetch(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/restart`,
    { method: "POST", headers: apiHeaders() },
  );
  if (!res.ok) {
    throw new Error(await parseError(res, `Failed to restart stream ${streamId}`));
  }
}

export async function stopStream(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetch(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/stop`,
    { method: "POST", headers: apiHeaders() },
  );
  if (!res.ok) {
    throw new Error(await parseError(res, `Failed to stop stream ${streamId}`));
  }
}

// --- 业务日志 SSE 实时流与历史复盘查询 ---

export function buildBizLogSseUrl(baseUrl: string, replay = 150): string {
  const qs = new URLSearchParams({ replay: String(replay) });
  const token = getApiToken();
  if (token) qs.set("token", token);
  return `${normalizeBase(baseUrl)}/api/logs/biz/stream?${qs.toString()}`;
}

export async function fetchBizLogDates(baseUrl: string): Promise<string[]> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/logs/biz/dates`, {
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to fetch biz log dates"));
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
): Promise<BizLogEntry[]> {
  // 仅拼接非空筛选条件，避免向后端传递空参数导致误过滤
  const qs = new URLSearchParams({ date: params.date });
  if (params.streamId) qs.set("stream_id", params.streamId);
  if (params.level) qs.set("level", params.level);
  if (params.keyword) qs.set("keyword", params.keyword);
  if (params.limit) qs.set("limit", String(params.limit));

  const res = await fetch(`${normalizeBase(baseUrl)}/api/logs/biz/history?${qs.toString()}`, {
    headers: apiHeaders(),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to fetch biz log history"));
  }
  const data = (await res.json()) as { items: BizLogEntry[] };
  return data.items ?? [];
}

export function buildBizLogDownloadUrl(baseUrl: string, date: string): string {
  const qs = new URLSearchParams({ date });
  const token = getApiToken();
  if (token) qs.set("token", token);
  return `${normalizeBase(baseUrl)}/api/logs/biz/download?${qs.toString()}`;
}
