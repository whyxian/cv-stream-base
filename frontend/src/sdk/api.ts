import type { BizLogEntry, BizLogLevel, StreamSummary } from "../types";

export const DEFAULT_API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000";

function normalizeBase(baseUrl: string): string {
  return baseUrl.replace(/\/+$/, "");
}

export async function fetchStreams(baseUrl: string): Promise<StreamSummary[]> {
  const res = await fetch(`${normalizeBase(baseUrl)}/api/streams`);
  if (!res.ok) {
    throw new Error(`Failed to fetch streams (${res.status})`);
  }
  const data = (await res.json()) as { items: StreamSummary[] };
  return data.items ?? [];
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
