import { useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  Copy,
  Download,
  History,
  Link2,
  Pause,
  Play,
  Search,
  Trash2,
  X,
} from "lucide-react";
import clsx from "clsx";
import {
  buildBizLogDownloadUrl,
  fetchBizLogDates,
  fetchBizLogHistory,
} from "../sdk/api";
import { useBizLogStore } from "../stores/useBizLogStore";
import { useStreamStore } from "../stores/useStreamStore";
import type { BizLogEntry, BizLogLevel } from "../types";

export interface BizLogPanelProps {
  /**
   * - "fixed"：固定绑定单个 `streamId`（适合“每路视频流配一个独立日志框”的场景）。
   * - "switchable"：提供流切换下拉框，并支持开启“跟随当前选中画面”联动。
   */
  mode: "fixed" | "switchable";
  /** `mode="fixed"` 时必填的流 ID。 */
  streamId?: string;
  /** 视频墙当前选中的焦点流 ID（开启“跟随选中画面”时生效）。 */
  activeStreamId?: string | null;
  /** `mode="switchable"` 时是否默认开启跟随焦点画面。 */
  defaultFollowFocus?: boolean;
  title?: string;
  compact?: boolean;
  className?: string;
}

const LEVEL_STYLES: Record<BizLogLevel, { badge: string; label: string; border: string }> = {
  INFO: {
    badge: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
    label: "正常",
    border: "border-l-emerald-500/60",
  },
  WARNING: {
    badge: "bg-amber-500/15 text-amber-300 border-amber-500/30",
    label: "提醒",
    border: "border-l-amber-500/80",
  },
  ERROR: {
    badge: "bg-rose-500/15 text-rose-300 border-rose-500/40",
    label: "异常",
    border: "border-l-rose-500",
  },
};

function formatTime(iso: string): string {
  const idx = iso.indexOf("T");
  if (idx === -1) return iso;
  return iso.slice(idx + 1, idx + 9);
}

/**
 * 通用现场业务日志展示框，同时覆盖两种常见形态：
 *   1) 单流专属日志框（`mode="fixed"`）
 *   2) 全局可切换 / 跟随画面焦点的日志框（`mode="switchable"`）
 * 内置近 15 天历史复盘弹窗与一键导出 `.log` 文件供 IT 排查。
 */
export function BizLogPanel({
  mode,
  streamId,
  activeStreamId,
  defaultFollowFocus = false,
  title,
  compact = false,
  className,
}: BizLogPanelProps) {
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);
  const entries = useBizLogStore((s) => s.entries);
  const sseStatus = useBizLogStore((s) => s.sseStatus);
  const clearLogs = useBizLogStore((s) => s.clear);

  const [selectedStream, setSelectedStream] = useState<string>("all");
  const [followFocus, setFollowFocus] = useState<boolean>(defaultFollowFocus);
  const [levelFilter, setLevelFilter] = useState<BizLogLevel | "ALL">("ALL");
  const [keyword, setKeyword] = useState<string>("");
  const [paused, setPaused] = useState<boolean>(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // 历史复盘弹窗状态
  const [historyOpen, setHistoryOpen] = useState(false);
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [historyEntries, setHistoryEntries] = useState<BizLogEntry[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);

  const scrollRef = useRef<HTMLDivElement | null>(null);

  const effectiveStreamId =
    mode === "fixed"
      ? (streamId ?? null)
      : followFocus && activeStreamId
        ? activeStreamId
        : selectedStream === "all"
          ? null
          : selectedStream;

  const filteredEntries = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return entries.filter((item) => {
      if (effectiveStreamId && item.stream_id !== effectiveStreamId) return false;
      if (levelFilter !== "ALL" && item.level !== levelFilter) return false;
      if (kw) {
        const hay = `${item.message} ${item.error_code ?? ""} ${item.stream_name ?? ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [entries, effectiveStreamId, levelFilter, keyword]);

  // 未暂停时自动滚动至最新一条日志
  useEffect(() => {
    if (paused || !scrollRef.current) return;
    scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [filteredEntries.length, paused]);

  // 打开历史复盘弹窗时加载近 15 天可用日期列表
  useEffect(() => {
    if (!historyOpen) return;
    void (async () => {
      try {
        const available = await fetchBizLogDates(apiBaseUrl);
        setDates(available);
        if (available.length > 0 && !selectedDate) {
          setSelectedDate(available[0]);
        }
      } catch {
        setDates([]);
      }
    })();
  }, [historyOpen, apiBaseUrl, selectedDate]);

  useEffect(() => {
    if (!historyOpen || !selectedDate) return;
    setHistoryLoading(true);
    void (async () => {
      try {
        const list = await fetchBizLogHistory(apiBaseUrl, {
          date: selectedDate,
          streamId: effectiveStreamId ?? undefined,
          level: levelFilter === "ALL" ? "" : levelFilter,
          keyword: keyword.trim() || undefined,
        });
        setHistoryEntries(list);
      } catch {
        setHistoryEntries([]);
      } finally {
        setHistoryLoading(false);
      }
    })();
  }, [historyOpen, selectedDate, apiBaseUrl, effectiveStreamId, levelFilter, keyword]);

  const handleCopyError = (entry: BizLogEntry) => {
    const text = `[${entry.ts}] ${entry.error_code ?? ""} ${entry.stream_name ?? entry.stream_id ?? ""} ${entry.message}`;
    void navigator.clipboard?.writeText(text);
    setCopiedId(entry.id);
    window.setTimeout(() => setCopiedId((cur) => (cur === entry.id ? null : cur)), 1500);
  };

  return (
    <div
      className={clsx(
        "relative flex min-h-0 flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900/90",
        className,
      )}
    >
      {/* 日志框标题与操作栏 */}
      <div
        className={clsx(
          "flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-950/75 px-3",
          compact ? "py-1.5" : "py-2",
        )}
      >
        <div className="flex items-center gap-2">
          <span
            className={clsx(
              "h-2 w-2 rounded-full",
              sseStatus === "connected"
                ? "bg-emerald-400"
                : sseStatus === "connecting"
                  ? "bg-amber-400 animate-pulse"
                  : "bg-rose-500",
            )}
            title={`实时日志通道：${sseStatus}`}
          />
          <span className="text-xs font-semibold text-slate-100">
            {title || (mode === "fixed" ? "运行日志" : "现场业务运行日志")}
          </span>
          <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
            {filteredEntries.length}
          </span>
        </div>

        <div className="flex items-center gap-1">
          {mode === "switchable" && (
            <>
              <select
                value={followFocus ? "__follow__" : selectedStream}
                onChange={(e) => {
                  if (e.target.value === "__follow__") {
                    setFollowFocus(true);
                  } else {
                    setFollowFocus(false);
                    setSelectedStream(e.target.value);
                  }
                }}
                className="max-w-[140px] rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[11px] text-slate-200 outline-none focus:border-sky-500"
              >
                <option value="all">全部视频流</option>
                <option value="__follow__">跟随选中画面</option>
                {streams.map((s) => (
                  <option key={s.stream_id} value={s.stream_id}>
                    {s.name}
                  </option>
                ))}
              </select>
              <button
                type="button"
                title="切换跟随当前焦点画面"
                onClick={() => setFollowFocus((v) => !v)}
                className={clsx(
                  "rounded p-1 transition-colors",
                  followFocus
                    ? "bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:bg-slate-800 hover:text-slate-100",
                )}
              >
                <Link2 className="h-3.5 w-3.5" />
              </button>
            </>
          )}

          <button
            type="button"
            title={paused ? "恢复自动滚屏" : "暂停自动滚屏"}
            onClick={() => setPaused((p) => !p)}
            className={clsx(
              "rounded p-1",
              paused
                ? "bg-amber-500/20 text-amber-300"
                : "text-slate-400 hover:bg-slate-800 hover:text-slate-100",
            )}
          >
            {paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
          </button>
          <button
            type="button"
            title="近15天历史复盘与导出"
            onClick={() => setHistoryOpen(true)}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-sky-300"
          >
            <History className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            title="清空当前显示"
            onClick={() => clearLogs(effectiveStreamId ?? undefined)}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-rose-300"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* 级别筛选与关键词搜索栏 */}
      {!compact && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-800/70 bg-slate-900/60 px-3 py-1.5">
          {(["ALL", "INFO", "WARNING", "ERROR"] as const).map((lvl) => (
            <button
              key={lvl}
              type="button"
              onClick={() => setLevelFilter(lvl)}
              className={clsx(
                "rounded px-2 py-0.5 text-[11px] font-medium transition-colors",
                levelFilter === lvl
                  ? "bg-sky-600 text-white"
                  : "bg-slate-800/80 text-slate-400 hover:text-slate-200",
              )}
            >
              {lvl === "ALL" ? "全部" : LEVEL_STYLES[lvl].label}
            </button>
          ))}

          <div className="relative ml-auto flex-1 min-w-[120px] max-w-[200px]">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
            <input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜关键词 / 错误码..."
              className="w-full rounded border border-slate-700/80 bg-slate-950 py-0.5 pl-6 pr-2 text-[11px] text-slate-200 placeholder:text-slate-500 outline-none focus:border-sky-500"
            />
          </div>
        </div>
      )}

      {/* 实时日志列表 */}
      <div
        ref={scrollRef}
        className="flex-1 space-y-1.5 overflow-y-auto p-2.5 text-xs"
      >
        {filteredEntries.length === 0 ? (
          <div className="flex h-full min-h-[100px] items-center justify-center text-slate-500">
            暂无运行日志，等待系统推送...
          </div>
        ) : (
          filteredEntries.map((entry) => {
            const style = LEVEL_STYLES[entry.level];
            return (
              <div
                key={entry.id}
                className={clsx(
                  "rounded-lg border border-slate-800/80 border-l-2 bg-slate-950/75 px-2.5 py-2",
                  style.border,
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono text-[10px] text-slate-400">
                      {formatTime(entry.ts)}
                    </span>
                    <span
                      className={clsx(
                        "rounded border px-1.5 py-0 text-[10px] font-medium",
                        style.badge,
                      )}
                    >
                      {style.label}
                    </span>
                    {mode === "switchable" && (entry.stream_name || entry.stream_id) && (
                      <span className="rounded bg-slate-800 px-1.5 py-0 text-[10px] text-sky-300">
                        {entry.stream_name || entry.stream_id}
                      </span>
                    )}
                    {entry.error_code && (
                      <button
                        type="button"
                        onClick={() => handleCopyError(entry)}
                        title="复制错误码发给 IT"
                        className="inline-flex items-center gap-1 rounded bg-rose-950/80 px-1.5 py-0 font-mono text-[10px] font-semibold text-rose-300 hover:bg-rose-900"
                      >
                        {entry.error_code}
                        {copiedId === entry.id ? (
                          <Check className="h-2.5 w-2.5 text-emerald-300" />
                        ) : (
                          <Copy className="h-2.5 w-2.5" />
                        )}
                      </button>
                    )}
                  </div>
                  {entry.repeat_count > 1 && (
                    <span className="rounded bg-slate-800 px-1.5 font-mono text-[10px] text-amber-300">
                      ×{entry.repeat_count}
                    </span>
                  )}
                </div>

                <p className="mt-1 leading-relaxed text-slate-200">{entry.message}</p>
                {entry.hint && (
                  <p className="mt-0.5 text-[11px] text-slate-400">
                    排查建议：{entry.hint}
                  </p>
                )}
              </div>
            );
          })
        )}
      </div>

      {/* 近 15 天历史日志复盘弹窗 */}
      {historyOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-xs">
          <div className="flex max-h-[82vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
              <div className="flex items-center gap-2">
                <History className="h-4 w-4 text-sky-400" />
                <span className="text-sm font-semibold text-slate-100">
                  现场日志历史复盘（自动保留近 15 天）
                </span>
              </div>
              <button
                type="button"
                onClick={() => setHistoryOpen(false)}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 bg-slate-950/60 px-4 py-2.5">
              <span className="text-xs text-slate-400">选择日期：</span>
              <select
                value={selectedDate}
                onChange={(e) => setSelectedDate(e.target.value)}
                className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-100 outline-none focus:border-sky-500"
              >
                {dates.length === 0 ? (
                  <option value="">暂无历史文件</option>
                ) : (
                  dates.map((d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))
                )}
              </select>

              {selectedDate && (
                <a
                  href={buildBizLogDownloadUrl(apiBaseUrl, selectedDate)}
                  download={`biz-log-${selectedDate}.log`}
                  className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500"
                >
                  <Download className="h-3.5 w-3.5" />
                  导出当天完整 .log 给 IT
                </a>
              )}
            </div>

            <div className="flex-1 space-y-1.5 overflow-y-auto p-4 text-xs">
              {historyLoading ? (
                <div className="py-12 text-center text-slate-400">正在加载历史日志...</div>
              ) : historyEntries.length === 0 ? (
                <div className="py-12 text-center text-slate-500">该条件下无历史日志记录</div>
              ) : (
                historyEntries.map((entry) => {
                  const style = LEVEL_STYLES[entry.level];
                  return (
                    <div
                      key={entry.id}
                      className={clsx(
                        "rounded-lg border border-slate-800 border-l-2 bg-slate-950/80 px-3 py-2",
                        style.border,
                      )}
                    >
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[11px] text-slate-400">{entry.ts}</span>
                        <span className={clsx("rounded border px-1.5 text-[10px]", style.badge)}>
                          {style.label}
                        </span>
                        {entry.error_code && (
                          <span className="font-mono text-[11px] text-rose-300">
                            {entry.error_code}
                          </span>
                        )}
                      </div>
                      <p className="mt-1 text-slate-200">{entry.message}</p>
                      {entry.hint && (
                        <p className="mt-0.5 text-[11px] text-slate-400">排查建议：{entry.hint}</p>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
