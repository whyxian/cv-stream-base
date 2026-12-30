import clsx from "clsx";
import {
  Check,
  Copy,
  Download,
  History,
  Link2,
  Pause,
  Play,
  RefreshCw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { type MessageKey, useI18n } from "../i18n";
import { downloadBizLogFile, fetchBizLogDates, fetchBizLogHistory } from "../sdk/api";
import { useBizLogStore } from "../stores/useBizLogStore";
import { useRuleStateStore } from "../stores/useRuleStateStore";
import { useStreamStore } from "../stores/useStreamStore";
import type { BizLogEntry, BizLogLevel, StreamsMeta } from "../types";
import { Tooltip } from "./Tooltip";

export interface BizLogPanelProps {
  mode: "fixed" | "switchable";
  streamId?: string;
  activeStreamId?: string | null;
  defaultFollowFocus?: boolean;
  title?: string;
  compact?: boolean;
  className?: string;
}

const LVL: Record<BizLogLevel, { dot: string; key: MessageKey; text: string; border: string }> = {
  INFO: {
    dot: "bg-(--plt-accent-bright)",
    key: "ui.logs.level_info",
    text: "text-(--plt-silver)",
    border: "border-l-(--plt-accent)",
  },
  WARNING: {
    dot: "bg-(--plt-warning)",
    key: "ui.logs.level_warning",
    text: "text-(--plt-warning)",
    border: "border-l-(--plt-warning)",
  },
  ERROR: {
    dot: "bg-(--plt-error)",
    key: "ui.logs.level_error",
    text: "text-(--plt-error)",
    border: "border-l-(--plt-error)",
  },
};

const MONO_TAG = "plt-mono border border-(--plt-hairline) bg-(--plt-surface) px-1.5 text-[10px]";
const FIELD_CLS =
  "plt-mono rounded-[3px] border border-(--plt-hairline) bg-(--plt-surface) text-white outline-none focus:border-white";
const fmtTime = (iso: string) =>
  iso.includes("T") ? iso.slice(iso.indexOf("T") + 1, iso.indexOf("T") + 9) : iso;

const matchesLogStream = (entry: BizLogEntry, streamId: string) =>
  entry.stream_id === streamId || Boolean(entry.related_stream_ids?.includes(streamId));

const resolveRuleLabel = (entry: BizLogEntry, meta: StreamsMeta | null): string | null => {
  if (!entry.rule_id && !entry.rule_name) return null;
  if (entry.rule_scope === "single" && meta && entry.rule_id) {
    const matched = meta.single_rules.find((r) => r.name === entry.rule_id);
    if (matched?.label) return matched.label;
  }
  return entry.rule_name || entry.rule_id || null;
};

function LogEntryRow({
  entry,
  loc,
  ruleLabel,
  showStream,
  fullTs,
  copied,
  onCopy,
}: {
  entry: BizLogEntry;
  loc: { message: string; hint?: string | null };
  ruleLabel?: string | null;
  showStream?: boolean;
  fullTs?: boolean;
  copied?: boolean;
  onCopy?: (e: BizLogEntry) => void;
}) {
  const { t } = useI18n();
  const s = LVL[entry.level];
  return (
    <div
      className={clsx(
        "border-l-2",
        fullTs ? "px-4 py-2.5" : "px-3 py-2 transition-colors hover:bg-(--plt-surface)/80",
        s.border,
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={clsx(
              "plt-mono text-(--plt-graphite)",
              fullTs ? "text-[11px]" : "text-[10px]",
            )}
          >
            {fullTs ? entry.ts : fmtTime(entry.ts)}
          </span>
          <span className="inline-flex items-center gap-1 text-[10px] font-medium">
            <span className={clsx("h-1.5 w-1.5 rounded-full", s.dot)} />
            <span className={s.text}>{t(s.key)}</span>
          </span>
          {showStream && (entry.stream_name || entry.stream_id) && (
            <span className={clsx(MONO_TAG, "text-(--plt-silver)")}>
              {entry.stream_name || entry.stream_id}
            </span>
          )}
          {ruleLabel && (
            <span
              className={clsx(
                "rounded-xs border px-1.5 text-[10px]",
                entry.rule_scope === "multi"
                  ? "border-[#2b95d6]/50 bg-[#2b95d6]/15 text-[#7cc4f0]"
                  : "border-(--plt-hairline) bg-(--plt-floor) text-(--plt-silver)",
              )}
            >
              {entry.rule_scope === "multi" ? `${t("ui.logs.multi_rule_badge")} · ` : ""}
              {ruleLabel}
            </span>
          )}
          {entry.error_code &&
            (onCopy ? (
              <Tooltip label={t("ui.logs.copy_error")} align="left">
                <button
                  type="button"
                  onClick={() => onCopy(entry)}
                  className="plt-mono inline-flex items-center gap-1 rounded-xs border border-(--plt-error)/50 bg-(--plt-error)/15 px-1.5 text-[10px] font-semibold text-(--plt-error) hover:bg-(--plt-error)/25"
                >
                  {entry.error_code}
                  {copied ? (
                    <Check className="h-2.5 w-2.5 text-(--plt-accent-bright)" />
                  ) : (
                    <Copy className="h-2.5 w-2.5" />
                  )}
                </button>
              </Tooltip>
            ) : (
              <span className="plt-mono text-[11px] font-semibold text-(--plt-error)">
                {entry.error_code}
              </span>
            ))}
        </div>
        {!fullTs && entry.repeat_count > 1 && (
          <span className={clsx(MONO_TAG, "text-(--plt-warning)")}>×{entry.repeat_count}</span>
        )}
      </div>
      <p className={clsx("mt-1 text-white/90", !fullTs && "leading-relaxed")}>{loc.message}</p>
      {loc.hint && (
        <p className="mt-0.5 text-[11px] text-(--plt-graphite)">
          {t("ui.logs.hint_prefix", { hint: loc.hint })}
        </p>
      )}
    </div>
  );
}

function LogHistoryModal({
  apiBaseUrl,
  streamId,
  level,
  keyword,
  onClose,
}: {
  apiBaseUrl: string;
  streamId: string | null;
  level: BizLogLevel | "ALL";
  keyword: string;
  onClose: () => void;
}) {
  const { t, formatBizLog } = useI18n();
  const [dates, setDates] = useState<string[]>([]);
  const [date, setDate] = useState("");
  const [entries, setEntries] = useState<BizLogEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [dlErr, setDlErr] = useState<string | null>(null);
  const titleId = useId();
  const dateId = useId();
  const closeRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    void fetchBizLogDates(apiBaseUrl, ctrl.signal)
      .then((list) => {
        if (!ctrl.signal.aborted) {
          setDates(list);
          if (list.length > 0) setDate((c) => c || list[0]);
        }
      })
      .catch(() => !ctrl.signal.aborted && setDates([]));
    const prev = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      ctrl.abort();
      window.removeEventListener("keydown", onKey);
      if (prev?.isConnected) prev.focus();
    };
  }, [apiBaseUrl, onClose]);

  useEffect(() => {
    if (!date) return;
    const ctrl = new AbortController();
    setLoading(true);
    void fetchBizLogHistory(
      apiBaseUrl,
      {
        date,
        streamId: streamId ?? undefined,
        level: level === "ALL" ? "" : level,
        keyword: keyword || undefined,
      },
      ctrl.signal,
    )
      .then((list) => !ctrl.signal.aborted && setEntries(list))
      .catch(() => !ctrl.signal.aborted && setEntries([]))
      .finally(() => !ctrl.signal.aborted && setLoading(false));
    return () => ctrl.abort();
  }, [date, apiBaseUrl, streamId, level, keyword]);

  const handleDownload = async () => {
    if (!date || downloading) return;
    setDownloading(true);
    setDlErr(null);
    try {
      await downloadBizLogFile(apiBaseUrl, date, "log");
    } catch (err) {
      setDlErr(err instanceof Error ? err.message : t("ui.logs.download_failed"));
    } finally {
      setDownloading(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      onClick={(e) => e.target === e.currentTarget && onClose()}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4"
    >
      <div className="flex max-h-[82vh] w-full max-w-3xl flex-col overflow-hidden rounded-xs border border-(--plt-hairline-strong) bg-(--plt-surface) shadow-[0_4px_12px_rgba(0,0,0,0.4)]">
        <div className="flex items-center justify-between border-b border-(--plt-hairline) px-4 py-3">
          <div className="flex items-center gap-2">
            <span className="plt-mono text-[11px] text-(--plt-graphite)">/0.2.1</span>
            <History className="h-4 w-4 text-(--plt-silver)" />
            <span id={titleId} className="text-sm font-semibold text-white">
              {t("ui.logs.history_title")}
            </span>
          </div>
          <button
            ref={closeRef}
            type="button"
            aria-label={t("ui.common.close")}
            onClick={onClose}
            className="rounded-[3px] p-1 text-(--plt-silver) hover:bg-white/10 hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="flex flex-wrap items-center gap-2 border-b border-(--plt-hairline) bg-(--plt-floor) px-4 py-2.5">
          <label htmlFor={dateId} className="text-xs text-(--plt-silver)">
            {t("ui.logs.select_date")}
          </label>
          <select
            id={dateId}
            value={date}
            onChange={(e) => setDate(e.target.value)}
            className={clsx(FIELD_CLS, "px-2 py-1 text-xs")}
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
          {dlErr && <span className="text-[11px] text-(--plt-error)">{dlErr}</span>}
          {date && (
            <button
              type="button"
              disabled={downloading}
              onClick={() => void handleDownload()}
              className="ml-auto inline-flex items-center gap-1.5 rounded-sm bg-white px-3 py-1.5 text-xs font-semibold text-(--plt-surface) hover:bg-[#e6e6e6] disabled:opacity-50"
            >
              <Download className="h-3.5 w-3.5" />
              {t("ui.logs.download_daily_log")}
            </button>
          )}
        </div>
        <div className="flex-1 divide-y divide-[#aaaaaa]/15 overflow-y-auto bg-(--plt-floor) text-xs">
          {loading ? (
            <div className="py-12 text-center text-(--plt-silver)">
              {t("ui.logs.loading_history")}
            </div>
          ) : entries.length === 0 ? (
            <div className="py-12 text-center text-(--plt-graphite)">
              {t("ui.logs.empty_history")}
            </div>
          ) : (
            entries.map((e) => <LogEntryRow key={e.id} entry={e} loc={formatBizLog(e)} fullTs />)
          )}
        </div>
      </div>
    </div>
  );
}

/** 通用现场业务日志展示框（Palantir Gotham 暗色战术风） */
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
  const ruleMeta = useRuleStateStore((s) => s.meta);
  const sseStatus = useBizLogStore((s) => s.sseStatus);
  const reconnectSse = useBizLogStore((s) => s.reconnect);
  const clearLogs = useBizLogStore((s) => s.clear);

  const [selectedStream, setSelectedStream] = useState("all");
  const [followFocus, setFollowFocus] = useState(defaultFollowFocus);
  const [levelFilter, setLevelFilter] = useState<BizLogLevel | "ALL">("ALL");
  const [ruleFilter, setRuleFilter] = useState("");
  const [keyword, setKeyword] = useState("");
  const [debouncedKw, setDebouncedKw] = useState("");
  const [paused, setPaused] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const tm = window.setTimeout(() => setDebouncedKw(keyword.trim()), 300);
    return () => window.clearTimeout(tm);
  }, [keyword]);
  useEffect(
    () => () => {
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    },
    [],
  );

  const effectiveStreamId =
    mode === "fixed"
      ? (streamId ?? null)
      : followFocus && activeStreamId
        ? activeStreamId
        : selectedStream === "all"
          ? null
          : selectedStream;
  const localizedEntries = useMemo(
    () =>
      entries.map((entry) => ({
        entry,
        loc: formatBizLog(entry),
        ruleLabel: resolveRuleLabel(entry, ruleMeta),
      })),
    [entries, formatBizLog, ruleMeta],
  );

  // 规则筛选下拉选项：合并当前流历史已产生日志的规则来源与元信息中的活跃跨流规则
  const ruleOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const { entry, ruleLabel } of localizedEntries) {
      if (effectiveStreamId && !matchesLogStream(entry, effectiveStreamId)) continue;
      if (entry.rule_id && ruleLabel) {
        const prefix = entry.rule_scope === "multi" ? `${t("ui.logs.multi_rule_badge")} · ` : "";
        map.set(entry.rule_id, `${prefix}${ruleLabel}`);
      }
    }
    if (ruleMeta?.active_multi_rules) {
      for (const mr of ruleMeta.active_multi_rules) {
        if (effectiveStreamId && !mr.stream_ids.includes(effectiveStreamId)) continue;
        if (!map.has(mr.rule_id)) {
          map.set(mr.rule_id, `${t("ui.logs.multi_rule_badge")} · ${mr.name || mr.rule}`);
        }
      }
    }
    return Array.from(map.entries()).map(([id, label]) => ({ id, label }));
  }, [localizedEntries, effectiveStreamId, ruleMeta, t]);

  // 切流或当前规则选项不再包含已选 ruleFilter 时自动重置，避免锁死在空白面板
  useEffect(() => {
    if (!ruleFilter || ruleFilter === "__system__") return;
    if (!ruleOptions.some((opt) => opt.id === ruleFilter)) {
      setRuleFilter("");
    }
  }, [ruleFilter, ruleOptions]);

  const filteredEntries = useMemo(() => {
    const kw = debouncedKw.toLowerCase();
    return localizedEntries.filter(({ entry, loc, ruleLabel }) => {
      if (effectiveStreamId && !matchesLogStream(entry, effectiveStreamId)) return false;
      if (levelFilter !== "ALL" && entry.level !== levelFilter) return false;
      if (ruleFilter === "__system__" && entry.rule_id) return false;
      if (ruleFilter && ruleFilter !== "__system__" && entry.rule_id !== ruleFilter) return false;
      return (
        !kw ||
        `${loc.message} ${loc.hint ?? ""} ${entry.message} ${entry.error_code ?? ""} ${entry.stream_name ?? ""} ${ruleLabel ?? ""} ${entry.rule_id ?? ""}`
          .toLowerCase()
          .includes(kw)
      );
    });
  }, [localizedEntries, effectiveStreamId, levelFilter, ruleFilter, debouncedKw]);

  const lastId = filteredEntries[filteredEntries.length - 1]?.entry.id;
  useEffect(() => {
    if (!paused && scrollRef.current && lastId)
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [lastId, paused]);

  const handleCopy = (entry: BizLogEntry) => {
    void navigator.clipboard?.writeText(
      `[${entry.ts}] ${entry.error_code ?? ""} ${entry.stream_name ?? entry.stream_id ?? ""} ${formatBizLog(entry).message}`,
    );
    setCopiedId(entry.id);
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedId((c) => (c === entry.id ? null : c));
      copyTimerRef.current = null;
    }, 1500);
  };

  const actions = [
    ...(sseStatus !== "connected"
      ? [
          {
            k: "reconnect",
            l: t("ui.logs.reconnect"),
            fn: () => reconnectSse(),
            cls: "text-(--plt-warning) hover:bg-(--plt-warning)/20 hover:text-white",
            icon: <RefreshCw className="h-3.5 w-3.5" />,
          },
        ]
      : []),
    ...(mode === "switchable"
      ? [
          {
            k: "follow",
            l: t("ui.logs.toggle_follow_focus"),
            fn: () => setFollowFocus((v) => !v),
            cls: followFocus
              ? "bg-white text-(--plt-surface)"
              : "text-(--plt-silver) hover:bg-white/10 hover:text-white",
            icon: <Link2 className="h-3.5 w-3.5" />,
          },
        ]
      : []),
    {
      k: "pause",
      l: paused ? t("ui.logs.resume_scroll") : t("ui.logs.pause_scroll"),
      fn: () => setPaused((p) => !p),
      cls: paused
        ? "bg-(--plt-warning)/20 text-(--plt-warning)"
        : "text-(--plt-silver) hover:bg-white/10 hover:text-white",
      icon: paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />,
    },
    {
      k: "history",
      l: t("ui.logs.open_history"),
      fn: () => setHistoryOpen(true),
      cls: "text-(--plt-silver) hover:bg-white/10 hover:text-white",
      icon: <History className="h-3.5 w-3.5" />,
    },
    {
      k: "clear",
      l: t("ui.logs.clear_display"),
      fn: () => clearLogs(effectiveStreamId ?? undefined),
      cls: "text-(--plt-silver) hover:bg-white/10 hover:text-(--plt-error)",
      icon: <Trash2 className="h-3.5 w-3.5" />,
    },
  ];
  const dotCls =
    sseStatus === "connected"
      ? "bg-(--plt-accent-bright)"
      : sseStatus === "connecting"
        ? "animate-pulse bg-(--plt-warning)"
        : "bg-(--plt-error)";

  return (
    <div
      className={clsx(
        "relative flex min-h-0 flex-col overflow-hidden rounded-xs border border-(--plt-hairline) bg-(--plt-surface)",
        className,
      )}
    >
      <div
        className={clsx(
          "flex flex-wrap items-center justify-between gap-2 border-b border-(--plt-hairline) bg-(--plt-surface) px-3",
          compact ? "py-1.5" : "py-2",
        )}
      >
        <div className="flex items-center gap-2">
          {!compact && <span className="plt-mono text-[11px] text-(--plt-graphite)">/0.2</span>}
          <Tooltip label={t("ui.logs.sse_channel", { status: sseStatus })} align="left">
            <span className={clsx("h-2 w-2 rounded-full", dotCls)} />
          </Tooltip>
          <span className="text-xs font-semibold tracking-[0.02em] text-white">
            {title || (mode === "fixed" ? t("ui.logs.title_fixed") : t("ui.logs.title_switchable"))}
          </span>
          <span className="plt-mono border border-(--plt-hairline) bg-(--plt-floor) px-1.5 py-0.5 text-[10px] text-(--plt-silver)">
            {filteredEntries.length}
          </span>
        </div>
        <div className="flex items-center gap-1">
          {mode === "switchable" && (
            <select
              aria-label={t("ui.logs.all_streams")}
              value={followFocus ? "__follow__" : selectedStream}
              onChange={(e) => {
                if (e.target.value === "__follow__") setFollowFocus(true);
                else {
                  setFollowFocus(false);
                  setSelectedStream(e.target.value);
                }
              }}
              className="max-w-[140px] rounded-[3px] border border-(--plt-hairline) bg-(--plt-floor) px-1.5 py-0.5 text-[11px] text-white outline-none focus:border-white"
            >
              <option value="all">{t("ui.logs.all_streams")}</option>
              <option value="__follow__">{t("ui.logs.follow_focus")}</option>
              {streams.map((s) => (
                <option key={s.stream_id} value={s.stream_id}>
                  {s.name}
                </option>
              ))}
            </select>
          )}
          {actions.map((a) => (
            <Tooltip key={a.k} label={a.l}>
              <button
                type="button"
                aria-label={a.l}
                onClick={a.fn}
                className={clsx("rounded-[3px] p-1 transition-colors", a.cls)}
              >
                {a.icon}
              </button>
            </Tooltip>
          ))}
        </div>
      </div>

      <div
        className={clsx(
          "flex flex-wrap items-center gap-1.5 border-b border-(--plt-hairline) bg-(--plt-floor)",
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
                ? "bg-white text-(--plt-surface)"
                : "border border-(--plt-hairline) bg-(--plt-surface) text-(--plt-silver) hover:text-white",
            )}
          >
            {lvl === "ALL" ? t("ui.logs.level_all") : t(LVL[lvl].key)}
          </button>
        ))}
        {(ruleOptions.length > 0 || ruleFilter !== "") && (
          <select
            aria-label={t("ui.logs.rule_filter_label")}
            value={ruleFilter}
            onChange={(e) => setRuleFilter(e.target.value)}
            className={clsx(FIELD_CLS, "max-w-[160px] px-1.5 py-0.5 text-[11px]")}
          >
            <option value="">{t("ui.logs.all_sources")}</option>
            <option value="__system__">{t("ui.logs.system_only")}</option>
            {ruleOptions.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        )}
        <div className="relative ml-auto min-w-[110px] max-w-[180px] flex-1">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-(--plt-graphite)" />
          <input
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            placeholder={t("ui.logs.search_placeholder")}
            className={clsx(
              FIELD_CLS,
              "w-full py-0.5 pl-6 pr-2 text-[11px] placeholder:text-(--plt-graphite)",
            )}
          />
        </div>
      </div>

      <div
        ref={scrollRef}
        className="flex-1 divide-y divide-[#aaaaaa]/15 overflow-y-auto bg-(--plt-floor) text-xs"
      >
        {filteredEntries.length === 0 ? (
          <div className="flex h-full min-h-[100px] items-center justify-center text-(--plt-graphite)">
            {t("ui.logs.empty")}
          </div>
        ) : (
          filteredEntries.map(({ entry, loc, ruleLabel }) => (
            <LogEntryRow
              key={entry.id}
              entry={entry}
              loc={loc}
              ruleLabel={ruleLabel}
              showStream={mode === "switchable"}
              copied={copiedId === entry.id}
              onCopy={handleCopy}
            />
          ))
        )}
      </div>

      {historyOpen && (
        <LogHistoryModal
          apiBaseUrl={apiBaseUrl}
          streamId={effectiveStreamId}
          level={levelFilter}
          keyword={debouncedKw}
          onClose={() => setHistoryOpen(false)}
        />
      )}
    </div>
  );
}
