import clsx from "clsx";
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
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { type MessageKey, useI18n } from "../i18n";
import { fetchBizLogDates, fetchBizLogHistory } from "../sdk/api";
import { useBizLogStore } from "../stores/useBizLogStore";
import { useStreamStore } from "../stores/useStreamStore";
import type { BizLogEntry, BizLogLevel } from "../types";
import { Tooltip } from "./Tooltip";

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

const LEVEL_STYLES: Record<
  BizLogLevel,
  { dot: string; labelKey: MessageKey; text: string; border: string }
> = {
  INFO: {
    dot: "bg-[#3d8b68]",
    labelKey: "ui.logs.level_info",
    text: "text-[#aaaaaa]",
    border: "border-l-[#2b5945]",
  },
  WARNING: {
    dot: "bg-[#d4a017]",
    labelKey: "ui.logs.level_warning",
    text: "text-[#d4a017]",
    border: "border-l-[#d4a017]",
  },
  ERROR: {
    dot: "bg-[#ff4136]",
    labelKey: "ui.logs.level_error",
    text: "text-[#ff4136]",
    border: "border-l-[#ff4136]",
  },
};

function formatTime(iso: string): string {
  const idx = iso.indexOf("T");
  if (idx === -1) return iso;
  return iso.slice(idx + 1, idx + 9);
}

/**
 * 通用现场业务日志展示框（Palantir Gotham 暗色战术风），同时覆盖两种常见形态：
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
  const { t, formatBizLog } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);
  const entries = useBizLogStore((s) => s.entries);
  const sseStatus = useBizLogStore((s) => s.sseStatus);
  const clearLogs = useBizLogStore((s) => s.clear);

  const [selectedStream, setSelectedStream] = useState<string>("all");
  const [followFocus, setFollowFocus] = useState<boolean>(defaultFollowFocus);
  const [levelFilter, setLevelFilter] = useState<BizLogLevel | "ALL">("ALL");
  const [keyword, setKeyword] = useState<string>("");
  const [debouncedKeyword, setDebouncedKeyword] = useState<string>("");
  const [paused, setPaused] = useState<boolean>(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // 历史复盘弹窗状态
  const [historyOpen, setHistoryOpen] = useState(false);
  const [dates, setDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string>("");
  const [historyEntries, setHistoryEntries] = useState<BizLogEntry[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [downloadingLog, setDownloadingLog] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const historyTitleId = useId();

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedKeyword(keyword.trim());
    }, 300);
    return () => window.clearTimeout(timer);
  }, [keyword]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  // 1) 双模式目标流解析：
  //    - fixed 模式：锁定组件绑定的单个 streamId（单流专属日志框）
  //    - switchable 模式：开启“跟随焦点”且存在有效焦点流时追踪 activeStreamId，否则按手动下拉框过滤（all 代表全量）
  const effectiveStreamId =
    mode === "fixed"
      ? (streamId ?? null)
      : followFocus && activeStreamId
        ? activeStreamId
        : selectedStream === "all"
          ? null
          : selectedStream;

  // 2) 对实时日志池执行组合过滤：流 ID -> 级别 -> 多字段关键词（当前语言翻译正文、排查建议、错误码、流名称）
  const filteredEntries = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return entries.filter((item) => {
      if (effectiveStreamId && item.stream_id !== effectiveStreamId) return false;
      if (levelFilter !== "ALL" && item.level !== levelFilter) return false;
      if (kw) {
        const localized = formatBizLog(item);
        const hay =
          `${localized.message} ${localized.hint ?? ""} ${item.message} ${item.error_code ?? ""} ${item.stream_name ?? ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [entries, effectiveStreamId, levelFilter, keyword, formatBizLog]);

  const lastEntryId = filteredEntries[filteredEntries.length - 1]?.id;

  // 3) 未暂停滚屏时，每次新日志到达（即使达到 500 条上限滚动淘汰旧记录）自动滚到底部，方便现场值守持续盯屏
  useEffect(() => {
    if (paused || !scrollRef.current || !lastEntryId) return;
    scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [lastEntryId, paused]);

  // 4) 历史复盘弹窗两段式加载：
  //    4.1) 打开弹窗时先拉取近 15 天有日志落盘的日期列表，若未选日期则默认选中最新一天
  useEffect(() => {
    if (!historyOpen) return;
    setDownloadError(null);
    const controller = new AbortController();
    const fetchDates = fetchBizLogDates as (
      base: string,
      signal?: AbortSignal,
    ) => ReturnType<typeof fetchBizLogDates>;
    void (async () => {
      try {
        const available = await fetchDates(apiBaseUrl, controller.signal);
        if (controller.signal.aborted) return;
        setDates(available);
        if (available.length > 0) {
          setSelectedDate((cur) => cur || available[0]);
        }
      } catch {
        if (!controller.signal.aborted) {
          setDates([]);
        }
      }
    })();
    return () => controller.abort();
  }, [historyOpen, apiBaseUrl]);

  useEffect(() => {
    if (!historyOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setHistoryOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [historyOpen]);

  //    4.2) 日期就绪或当前过滤条件（流/级别/防抖关键词）变化时，复用实时面板的过滤条件查询后端历史日志
  useEffect(() => {
    if (!historyOpen || !selectedDate) return;
    const controller = new AbortController();
    const fetchHistory = fetchBizLogHistory as (
      base: string,
      query: Parameters<typeof fetchBizLogHistory>[1],
      signal?: AbortSignal,
    ) => ReturnType<typeof fetchBizLogHistory>;
    setHistoryLoading(true);
    void (async () => {
      try {
        const list = await fetchHistory(
          apiBaseUrl,
          {
            date: selectedDate,
            streamId: effectiveStreamId ?? undefined,
            level: levelFilter === "ALL" ? "" : levelFilter,
            keyword: debouncedKeyword || undefined,
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setHistoryEntries(list);
      } catch {
        if (!controller.signal.aborted) {
          setHistoryEntries([]);
        }
      } finally {
        if (!controller.signal.aborted) {
          setHistoryLoading(false);
        }
      }
    })();
    return () => controller.abort();
  }, [historyOpen, selectedDate, apiBaseUrl, effectiveStreamId, levelFilter, debouncedKeyword]);

  const handleDownloadHistoryLog = async () => {
    if (!selectedDate || downloadingLog) return;
    setDownloadingLog(true);
    setDownloadError(null);
    try {
      const params = new URLSearchParams({ date: selectedDate, format: "log" });
      const base = apiBaseUrl.trim().replace(/\/+$/, "");
      const url = `${base}/api/logs/biz/download?${params.toString()}`;
      const token = useStreamStore.getState().apiToken.trim();
      const headers: Record<string, string> = {};
      if (token) {
        headers["X-API-Key"] = token;
      }
      const res = await fetch(url, { headers });
      if (!res.ok) {
        throw new Error(`${t("ui.logs.download_failed")} (HTTP ${res.status})`);
      }
      const blob = await res.blob();
      const blobUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = blobUrl;
      anchor.download = `biz-log-${selectedDate}.log`;
      anchor.click();
      URL.revokeObjectURL(blobUrl);
    } catch (err) {
      setDownloadError(err instanceof Error ? err.message : t("ui.logs.download_failed"));
    } finally {
      setDownloadingLog(false);
    }
  };

  // 5) 一键复制单条错误摘要（时间 + 错误码 + 流名 + 当前语言翻译后的内容）便于发给 IT 排查，1.5s 后复位图标状态
  const handleCopyError = (entry: BizLogEntry) => {
    const localized = formatBizLog(entry);
    const text = `[${entry.ts}] ${entry.error_code ?? ""} ${entry.stream_name ?? entry.stream_id ?? ""} ${localized.message}`;
    void navigator.clipboard?.writeText(text);
    setCopiedId(entry.id);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedId((cur) => (cur === entry.id ? null : cur));
      copyTimerRef.current = null;
    }, 1500);
  };

  return (
    <div
      className={clsx(
        "relative flex min-h-0 flex-col overflow-hidden rounded-[2px] border border-[#aaaaaa]/25 bg-[#1e2124]",
        className,
      )}
    >
      {/* 日志框标题与操作栏 */}
      <div
        className={clsx(
          "flex flex-wrap items-center justify-between gap-2 border-b border-[#aaaaaa]/20 bg-[#1e2124] px-3",
          compact ? "py-1.5" : "py-2",
        )}
      >
        <div className="flex items-center gap-2">
          {!compact && <span className="plt-mono text-[11px] text-[#767676]">/0.2</span>}
          <Tooltip label={t("ui.logs.sse_channel", { status: sseStatus })} align="left">
            <span
              className={clsx(
                "h-2 w-2 rounded-full",
                sseStatus === "connected"
                  ? "bg-[#3d8b68]"
                  : sseStatus === "connecting"
                    ? "bg-[#d4a017] animate-pulse"
                    : "bg-[#ff4136]",
              )}
            />
          </Tooltip>
          <span className="text-xs font-semibold tracking-[0.02em] text-white">
            {title || (mode === "fixed" ? t("ui.logs.title_fixed") : t("ui.logs.title_switchable"))}
          </span>
          <span className="plt-mono border border-[#aaaaaa]/20 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa]">
            {filteredEntries.length}
          </span>
        </div>

        <div className="flex items-center gap-1">
          {mode === "switchable" && (
            <>
              <select
                aria-label={t("ui.logs.all_streams")}
                value={followFocus ? "__follow__" : selectedStream}
                onChange={(e) => {
                  if (e.target.value === "__follow__") {
                    setFollowFocus(true);
                  } else {
                    setFollowFocus(false);
                    setSelectedStream(e.target.value);
                  }
                }}
                className="max-w-[140px] rounded-[3px] border border-[#aaaaaa]/25 bg-[#141619] px-1.5 py-0.5 text-[11px] text-white outline-none focus:border-white"
              >
                <option value="all">{t("ui.logs.all_streams")}</option>
                <option value="__follow__">{t("ui.logs.follow_focus")}</option>
                {streams.map((s) => (
                  <option key={s.stream_id} value={s.stream_id}>
                    {s.name}
                  </option>
                ))}
              </select>
              <Tooltip label={t("ui.logs.toggle_follow_focus")}>
                <button
                  type="button"
                  aria-label={t("ui.logs.toggle_follow_focus")}
                  onClick={() => setFollowFocus((v) => !v)}
                  className={clsx(
                    "rounded-[3px] p-1 transition-colors",
                    followFocus
                      ? "bg-white text-[#1e2124]"
                      : "text-[#aaaaaa] hover:bg-white/10 hover:text-white",
                  )}
                >
                  <Link2 className="h-3.5 w-3.5" />
                </button>
              </Tooltip>
            </>
          )}

          <Tooltip label={paused ? t("ui.logs.resume_scroll") : t("ui.logs.pause_scroll")}>
            <button
              type="button"
              aria-label={paused ? t("ui.logs.resume_scroll") : t("ui.logs.pause_scroll")}
              onClick={() => setPaused((p) => !p)}
              className={clsx(
                "rounded-[3px] p-1",
                paused
                  ? "bg-[#d4a017]/20 text-[#d4a017]"
                  : "text-[#aaaaaa] hover:bg-white/10 hover:text-white",
              )}
            >
              {paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
            </button>
          </Tooltip>
          <Tooltip label={t("ui.logs.open_history")}>
            <button
              type="button"
              aria-label={t("ui.logs.open_history")}
              onClick={() => setHistoryOpen(true)}
              className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              <History className="h-3.5 w-3.5" />
            </button>
          </Tooltip>
          <Tooltip label={t("ui.logs.clear_display")}>
            <button
              type="button"
              aria-label={t("ui.logs.clear_display")}
              onClick={() => clearLogs(effectiveStreamId ?? undefined)}
              className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-[#ff4136]"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </Tooltip>
        </div>
      </div>

      {/* 级别筛选与关键词搜索栏（紧凑模式下同样保留，仅收紧内边距以节省卡片高度） */}
      <div
        className={clsx(
          "flex flex-wrap items-center gap-1.5 border-b border-[#aaaaaa]/20 bg-[#141619]",
          compact ? "px-2.5 py-1" : "px-3 py-1.5",
        )}
      >
        {(["ALL", "INFO", "WARNING", "ERROR"] as const).map((lvl) => (
          <button
            key={lvl}
            type="button"
            onClick={() => setLevelFilter(lvl)}
            className={clsx(
              "rounded-[3px] px-2 py-0.5 text-[11px] font-medium transition-colors",
              levelFilter === lvl
                ? "bg-white text-[#1e2124]"
                : "border border-[#aaaaaa]/20 bg-[#1e2124] text-[#aaaaaa] hover:text-white",
            )}
          >
            {lvl === "ALL" ? t("ui.logs.level_all") : t(LEVEL_STYLES[lvl].labelKey)}
          </button>
        ))}

        <div className="relative ml-auto min-w-[110px] max-w-[180px] flex-1">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-[#767676]" />
          <input
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            placeholder={t("ui.logs.search_placeholder")}
            className="plt-mono w-full rounded-[3px] border border-[#aaaaaa]/25 bg-[#1e2124] py-0.5 pl-6 pr-2 text-[11px] text-white placeholder:text-[#767676] outline-none focus:border-white"
          />
        </div>
      </div>

      {/* 实时日志列表（Palantir feed-row 1px 细线分隔风格；支持一键切语言实时重渲染） */}
      <div
        ref={scrollRef}
        className="flex-1 divide-y divide-[#aaaaaa]/15 overflow-y-auto bg-[#141619] text-xs"
      >
        {filteredEntries.length === 0 ? (
          <div className="flex h-full min-h-[100px] items-center justify-center text-[#767676]">
            {t("ui.logs.empty")}
          </div>
        ) : (
          filteredEntries.map((entry) => {
            const style = LEVEL_STYLES[entry.level];
            const localized = formatBizLog(entry);
            return (
              <div
                key={entry.id}
                className={clsx(
                  "border-l-2 px-3 py-2 transition-colors hover:bg-[#1e2124]/80",
                  style.border,
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="plt-mono text-[10px] text-[#767676]">
                      {formatTime(entry.ts)}
                    </span>
                    <span className="inline-flex items-center gap-1 text-[10px] font-medium">
                      <span className={clsx("h-1.5 w-1.5 rounded-full", style.dot)} />
                      <span className={style.text}>{t(style.labelKey)}</span>
                    </span>
                    {mode === "switchable" && (entry.stream_name || entry.stream_id) && (
                      <span className="plt-mono border border-[#aaaaaa]/20 bg-[#1e2124] px-1.5 py-0 text-[10px] text-[#aaaaaa]">
                        {entry.stream_name || entry.stream_id}
                      </span>
                    )}
                    {entry.error_code && (
                      <Tooltip label={t("ui.logs.copy_error")} align="left">
                        <button
                          type="button"
                          onClick={() => handleCopyError(entry)}
                          className="plt-mono inline-flex items-center gap-1 rounded-[2px] border border-[#ff4136]/50 bg-[#ff4136]/15 px-1.5 py-0 text-[10px] font-semibold text-[#ff4136] hover:bg-[#ff4136]/25"
                        >
                          {entry.error_code}
                          {copiedId === entry.id ? (
                            <Check className="h-2.5 w-2.5 text-[#3d8b68]" />
                          ) : (
                            <Copy className="h-2.5 w-2.5" />
                          )}
                        </button>
                      </Tooltip>
                    )}
                  </div>
                  {entry.repeat_count > 1 && (
                    <span className="plt-mono border border-[#aaaaaa]/20 bg-[#1e2124] px-1.5 text-[10px] text-[#d4a017]">
                      ×{entry.repeat_count}
                    </span>
                  )}
                </div>

                <p className="mt-1 leading-relaxed text-white/90">{localized.message}</p>
                {localized.hint && (
                  <p className="mt-0.5 text-[11px] text-[#767676]">
                    {t("ui.logs.hint_prefix", { hint: localized.hint })}
                  </p>
                )}
              </div>
            );
          })
        )}
      </div>

      {/* 近 15 天历史日志复盘弹窗（零毛玻璃、硬朗 2px 边框） */}
      {historyOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby={historyTitleId}
          onClick={(e) => {
            if (e.target === e.currentTarget) {
              setHistoryOpen(false);
            }
          }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4"
        >
          <div className="flex max-h-[82vh] w-full max-w-3xl flex-col overflow-hidden rounded-[2px] border border-[#aaaaaa]/40 bg-[#1e2124] shadow-[0_4px_12px_rgba(0,0,0,0.4)]">
            <div className="flex items-center justify-between border-b border-[#aaaaaa]/25 px-4 py-3">
              <div className="flex items-center gap-2">
                <span className="plt-mono text-[11px] text-[#767676]">/0.2.1</span>
                <History className="h-4 w-4 text-[#aaaaaa]" />
                <span id={historyTitleId} className="text-sm font-semibold text-white">
                  {t("ui.logs.history_title")}
                </span>
              </div>
              <button
                type="button"
                aria-label={t("ui.common.close")}
                onClick={() => setHistoryOpen(false)}
                className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-2 border-b border-[#aaaaaa]/20 bg-[#141619] px-4 py-2.5">
              <label htmlFor="bizlog-history-date" className="text-xs text-[#aaaaaa]">
                {t("ui.logs.select_date")}
              </label>
              <select
                id="bizlog-history-date"
                value={selectedDate}
                onChange={(e) => setSelectedDate(e.target.value)}
                className="plt-mono rounded-[3px] border border-[#aaaaaa]/30 bg-[#1e2124] px-2 py-1 text-xs text-white outline-none focus:border-white"
              >
                {dates.length === 0 ? (
                  <option value="">{t("ui.logs.no_history_files")}</option>
                ) : (
                  dates.map((d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))
                )}
              </select>

              {downloadError && (
                <span className="text-[11px] text-[var(--plt-error)]">{downloadError}</span>
              )}

              {selectedDate && (
                <button
                  type="button"
                  disabled={downloadingLog}
                  onClick={() => void handleDownloadHistoryLog()}
                  className="ml-auto inline-flex items-center gap-1.5 rounded-[4px] bg-white px-3 py-1.5 text-xs font-semibold text-[#1e2124] hover:bg-[#e6e6e6] disabled:opacity-50"
                >
                  <Download className="h-3.5 w-3.5" />
                  {t("ui.logs.download_daily_log")}
                </button>
              )}
            </div>

            <div className="flex-1 divide-y divide-[#aaaaaa]/15 overflow-y-auto bg-[#141619] text-xs">
              {historyLoading ? (
                <div className="py-12 text-center text-[#aaaaaa]">
                  {t("ui.logs.loading_history")}
                </div>
              ) : historyEntries.length === 0 ? (
                <div className="py-12 text-center text-[#767676]">{t("ui.logs.empty_history")}</div>
              ) : (
                historyEntries.map((entry) => {
                  const style = LEVEL_STYLES[entry.level];
                  const localized = formatBizLog(entry);
                  return (
                    <div key={entry.id} className={clsx("border-l-2 px-4 py-2.5", style.border)}>
                      <div className="flex items-center gap-2">
                        <span className="plt-mono text-[11px] text-[#767676]">{entry.ts}</span>
                        <span className={clsx("text-[10px] font-medium", style.text)}>
                          ● {t(style.labelKey)}
                        </span>
                        {entry.error_code && (
                          <span className="plt-mono text-[11px] font-semibold text-[#ff4136]">
                            {entry.error_code}
                          </span>
                        )}
                      </div>
                      <p className="mt-1 text-white/90">{localized.message}</p>
                      {localized.hint && (
                        <p className="mt-0.5 text-[11px] text-[#767676]">
                          {t("ui.logs.hint_prefix", { hint: localized.hint })}
                        </p>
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
