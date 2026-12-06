import type {
  BizLogEntry,
  BizLogLevel,
  RtspProbeResult,
  StreamItemConfig,
  StreamsMeta,
  StreamSummary,
} from "../types";

// Docker Web 模式默认同源相对路径（由 Nginx 反代 /api）；Electron 桌面端（file://）默认连本机 8000
export const DEFAULT_API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL !== undefined
    ? import.meta.env.VITE_API_BASE_URL
    : typeof window !== "undefined" && window.location.protocol.startsWith("http") && !import.meta.env.DEV
      ? ""
      : "http://127.0.0.1:8000";

function normalizeBase(baseUrl: string): string {
  return baseUrl.replace(/\/+$/, "");
}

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

export async function fetchStreams(baseUrl: string): Promise<StreamSummary[]> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams`);
  if (!res.ok) {
    throw new Error(await parseError(res, "获取视频流列表失败"));
  }
  const data = (await res.json()) as { items: StreamSummary[] };
  return data.items ?? [];
}

export async function fetchStreamsMeta(baseUrl: string): Promise<StreamsMeta> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/meta`);
  if (!res.ok) {
    throw new Error(await parseError(res, "获取流配置元信息失败"));
  }
  return (await res.json()) as StreamsMeta;
}

export async function fetchStreamConfig(
  baseUrl: string,
  streamId: string,
): Promise<StreamItemConfig> {
  const res = await fetch(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/config`,
  );
  if (!res.ok) {
    throw new Error(await parseError(res, `获取流配置失败: ${streamId}`));
  }
  return (await res.json()) as StreamItemConfig;
}

export async function createStreamConfig(
  baseUrl: string,
  config: StreamItemConfig,
): Promise<StreamSummary> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "新增摄像头配置失败"));
  }
  const data = (await res.json()) as { item: StreamSummary };
  return data.item;
}

export async function updateStreamConfig(
  baseUrl: string,
  streamId: string,
  config: StreamItemConfig,
): Promise<StreamSummary> {
  const res = await fetch(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    },
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "更新摄像头配置失败"));
  }
  const data = (await res.json()) as { item: StreamSummary };
  return data.item;
}

export async function deleteStreamConfig(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetch(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}`,
    { method: "DELETE" },
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "删除摄像头配置失败"));
  }
}

export async function probeRtspStream(
  baseUrl: string,
  params: { rtsp_url: string; transport?: "tcp" | "udp"; timeout_sec?: number },
): Promise<RtspProbeResult> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/probe`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "RTSP 连通性探测失败"));
  }
  return (await res.json()) as RtspProbeResult;
}

export async function exportStreamConfigs(baseUrl: string): Promise<StreamItemConfig[]> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams/export`);
  if (!res.ok) {
    throw new Error(await parseError(res, "导出配置失败"));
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
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items, replace }),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "批量导入配置失败"));
  }
  return (await res.json()) as { imported: number; stream_ids: string[] };
}

export async function restartStream(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetch(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/restart`,
    { method: "POST" },
  );
  if (!res.ok) {
    throw new Error(`Failed to restart stream ${streamId} (${res.status})`);
  }
}

export async function stopStream(baseUrl: string, streamId: string): Promise<void> {
  const res = await fetch(
    `${normalizeBase(baseUrl)}/api/streams/${encodeURIComponent(streamId)}/stop`,
    { method: "POST" },
  );
  if (!res.ok) {
    throw new Error(`Failed to stop stream ${streamId} (${res.status})`);
  }
}

export function buildBizLogSseUrl(baseUrl: string, replay = 150): string {
  return `${normalizeBase(baseUrl)}/api/logs/biz/stream?replay=${replay}`;
}

export async function fetchBizLogDates(baseUrl: string): Promise<string[]> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/logs/biz/dates`);
  if (!res.ok) {
    throw new Error(`Failed to fetch biz log dates (${res.status})`);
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
  const qs = new URLSearchParams({ date: params.date });
  if (params.streamId) qs.set("stream_id", params.streamId);
  if (params.level) qs.set("level", params.level);
  if (params.keyword) qs.set("keyword", params.keyword);
  if (params.limit) qs.set("limit", String(params.limit));

  const res = await fetch(`${normalizeBase(baseUrl)}/api/logs/biz/history?${qs.toString()}`);
  if (!res.ok) {
    throw new Error(`Failed to fetch biz log history (${res.status})`);
  }
  const data = (await res.json()) as { items: BizLogEntry[] };
  return data.items ?? [];
}

export function buildBizLogDownloadUrl(baseUrl: string, date: string): string {
  return `${normalizeBase(baseUrl)}/api/logs/biz/download?date=${encodeURIComponent(date)}`;
}
