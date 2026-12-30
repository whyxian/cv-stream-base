import clsx from "clsx";
import { Clock, Download, Image as ImageIcon, RefreshCw, X } from "lucide-react";
import { memo, useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "../../i18n";
import {
  downloadStatsCsv,
  fetchEventSnapshotBlobUrl,
  fetchStatsEvents,
  fetchStatsSummary,
} from "../../sdk/api";
import { useStreamStore } from "../../stores/useStreamStore";
import type { StatsEventItem, StatsSummaryData } from "../../types";
import { SegmentedTabs } from "../SegmentedTabs";
import { ShiftConfigModal } from "./ShiftConfigModal";
import { StatsTrendChart } from "./StatsTrendChart";

function formatLocalDate(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function getDateRange(daysBack: number): { start: string; end: string } {
  const end = new Date();
  const start = new Date();
  start.setDate(end.getDate() - daysBack);
  return { start: formatLocalDate(start), end: formatLocalDate(end) };
}

/**
 * 工位合规与班次统计工作台：
 * 包含顶部筛选栏（日期预设/工位/班次/班次配置/导出 CSV）、KPI 汇总卡、SVG 趋势图、工位明细表与下钻抓拍预览。
 */
export const StatsWorkspace = memo(function StatsWorkspace() {
  const { t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);

  const [preset, setPreset] = useState<"1d" | "7d" | "30d">("7d");
  const [startDate, setStartDate] = useState(() => getDateRange(6).start);
  const [endDate, setEndDate] = useState(() => getDateRange(6).end);
  const [stationId, setStationId] = useState("");
  const [shiftId, setShiftId] = useState("");
  const [summary, setSummary] = useState<StatsSummaryData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [shiftModalOpen, setShiftModalOpen] = useState(false);

  // 下钻抽屉与抓拍预览状态
  const [drillStation, setDrillStation] = useState<string | null>(null);
  const [outcomeFilter, setOutcomeFilter] = useState<"" | "compliant" | "non_compliant">("");
  const [events, setEvents] = useState<StatsEventItem[]>([]);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [snapshotUrl, setSnapshotUrl] = useState<string | null>(null);
  const [snapshotEvent, setSnapshotEvent] = useState<StatsEventItem | null>(null);
  const [snapshotError, setSnapshotError] = useState<string | null>(null);
  const snapshotAbortRef = useRef<AbortController | null>(null);

  const loadSummary = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const data = await fetchStatsSummary(
          apiBaseUrl,
          { startDate, endDate, stationId, shiftId },
          signal,
        );
        if (!signal?.aborted) setSummary(data);
      } catch (err: unknown) {
        if (!signal?.aborted) setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [apiBaseUrl, startDate, endDate, stationId, shiftId],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadSummary(controller.signal);
    return () => controller.abort();
  }, [loadSummary]);

  // 工位与班次联动：若当前选中班次不在新工位可选班次列表中，自动重置为全部班次
  useEffect(() => {
    if (!shiftId || !summary) return;
    const valid = summary.available_shifts.some((sh) => sh.shift_id === shiftId);
    if (!valid) {
      setShiftId("");
    }
  }, [shiftId, summary]);

  useEffect(() => {
    if (!drillStation) return;
    const controller = new AbortController();
    setEventsLoading(true);
    fetchStatsEvents(
      apiBaseUrl,
      {
        startDate,
        endDate,
        stationId: drillStation,
        shiftId,
        outcome: outcomeFilter,
        limit: 200,
      },
      controller.signal,
    )
      .then((items) => {
        if (!controller.signal.aborted) setEvents(items);
      })
      .catch(() => {
        if (!controller.signal.aborted) setEvents([]);
      })
      .finally(() => {
        if (!controller.signal.aborted) setEventsLoading(false);
      });
    return () => controller.abort();
  }, [apiBaseUrl, startDate, endDate, shiftId, drillStation, outcomeFilter]);

  useEffect(() => {
    return () => {
      if (snapshotUrl) URL.revokeObjectURL(snapshotUrl);
    };
  }, [snapshotUrl]);

  const applyPreset = (next: "1d" | "7d" | "30d") => {
    setPreset(next);
    const range = getDateRange(next === "1d" ? 0 : next === "7d" ? 6 : 29);
    setStartDate(range.start);
    setEndDate(range.end);
  };

  const openSnapshot = async (ev: StatsEventItem) => {
    snapshotAbortRef.current?.abort();
    const controller = new AbortController();
    snapshotAbortRef.current = controller;
    if (snapshotUrl) URL.revokeObjectURL(snapshotUrl);
    setSnapshotEvent(ev);
    setSnapshotUrl(null);
    setSnapshotError(null);
    try {
      const url = await fetchEventSnapshotBlobUrl(apiBaseUrl, ev.id);
      if (controller.signal.aborted) {
        URL.revokeObjectURL(url);
        return;
      }
      setSnapshotUrl(url);
    } catch {
      if (!controller.signal.aborted) {
        setSnapshotUrl(null);
        setSnapshotError(t("ui.stats.snapshot_load_failed"));
      }
    }
  };

  useEffect(() => () => snapshotAbortRef.current?.abort(), []);

  const handleExportCsv = async () => {
    try {
      setError(null);
      await downloadStatsCsv(apiBaseUrl, { startDate, endDate, stationId, shiftId });
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const kpi = summary?.kpi ?? { compliant: 0, non_compliant: 0, total: 0, compliance_rate: 0 };

  return (
    <div className="flex h-full min-h-0 overflow-hidden">
      {/* 左侧主统计区（打开明细时自动向左让出空间，无遮罩阻挡） */}
      <div className="flex min-w-0 flex-1 flex-col gap-3 overflow-y-auto p-3">
        {/* 顶部筛选栏 */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xs border border-(--plt-hairline) bg-(--plt-surface) px-3 py-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="plt-mono text-[11px] text-(--plt-graphite)">/0.5</span>
            <span className="font-semibold text-white">{t("ui.stats.title")}</span>
            <SegmentedTabs
              value={preset}
              onChange={applyPreset}
              buttonClassName="px-2 py-1 text-[11px]"
              items={[
                { id: "1d", label: t("ui.stats.preset_today") },
                { id: "7d", label: t("ui.stats.preset_7d") },
                { id: "30d", label: t("ui.stats.preset_30d") },
              ]}
            />
            <input
              type="date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="plt-mono rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-2 py-1 text-[11px] text-white outline-none focus:border-white"
            />
            <span className="text-(--plt-graphite)">→</span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="plt-mono rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-2 py-1 text-[11px] text-white outline-none focus:border-white"
            />
            <select
              value={stationId}
              onChange={(e) => setStationId(e.target.value)}
              className="rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-2 py-1 text-[11px] text-white outline-none focus:border-white"
            >
              <option value="">{t("ui.stats.all_stations")}</option>
              {(summary?.available_stations ?? []).map((sid) => (
                <option key={sid} value={sid}>
                  {sid}
                </option>
              ))}
            </select>
            <select
              value={shiftId}
              onChange={(e) => setShiftId(e.target.value)}
              className="rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-2 py-1 text-[11px] text-white outline-none focus:border-white"
            >
              <option value="">{t("ui.stats.all_shifts")}</option>
              {(summary?.available_shifts ?? []).map((sh) => (
                <option key={sh.shift_id} value={sh.shift_id}>
                  {sh.shift_name}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <button
              type="button"
              onClick={() => void loadSummary()}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded-sm border border-(--plt-hairline-strong) px-2.5 py-1 text-(--plt-silver) hover:border-white hover:text-white disabled:opacity-50"
            >
              <RefreshCw className={clsx("h-3.5 w-3.5", loading && "animate-spin")} />
            </button>
            <button
              type="button"
              onClick={() => setShiftModalOpen(true)}
              className="inline-flex items-center gap-1 rounded-sm border border-(--plt-hairline-strong) px-2.5 py-1 text-white hover:border-white hover:bg-white/10"
            >
              <Clock className="h-3.5 w-3.5" />
              {t("ui.stats.shift_config")}
            </button>
            <button
              type="button"
              onClick={() => void handleExportCsv()}
              className="inline-flex items-center gap-1 rounded-sm bg-white px-2.5 py-1 font-semibold text-(--plt-surface) hover:bg-[#e6e6e6]"
            >
              <Download className="h-3.5 w-3.5" />
              {t("ui.stats.export_csv")}
            </button>
          </div>
        </div>

        {error && (
          <div className="rounded-xs border border-(--plt-error)/50 bg-(--plt-error)/15 px-3 py-2 text-xs text-[#ff857e]">
            {error}
          </div>
        )}

        {/* KPI 汇总卡片 */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="rounded-xs border border-(--plt-hairline) bg-(--plt-surface) p-4">
            <div className="text-[11px] text-(--plt-silver)">{t("ui.stats.kpi_compliant")}</div>
            <div className="plt-mono mt-1.5 text-2xl font-semibold text-(--plt-accent-bright)">
              {kpi.compliant}
            </div>
          </div>
          <div className="rounded-xs border border-(--plt-hairline) bg-(--plt-surface) p-4">
            <div className="text-[11px] text-(--plt-silver)">{t("ui.stats.kpi_non_compliant")}</div>
            <div className="plt-mono mt-1.5 text-2xl font-semibold text-(--plt-error)">
              {kpi.non_compliant}
            </div>
          </div>
          <div className="rounded-xs border border-(--plt-hairline) bg-(--plt-surface) p-4">
            <div className="text-[11px] text-(--plt-silver)">{t("ui.stats.kpi_rate")}</div>
            <div className="plt-mono mt-1.5 flex items-baseline gap-2">
              <span className="text-2xl font-semibold text-white">
                {kpi.compliance_rate.toFixed(1)}%
              </span>
              <span className="text-[11px] text-(--plt-graphite)">
                {t("ui.stats.kpi_total", { count: kpi.total })}
              </span>
            </div>
          </div>
        </div>

        {/* 按日 / 班次柱状趋势图 */}
        <div className="rounded-xs border border-(--plt-hairline) bg-(--plt-surface) p-3">
          <div className="mb-2 text-xs font-semibold text-white">{t("ui.stats.trend_title")}</div>
          <StatsTrendChart points={summary?.trend ?? []} />
        </div>

        {/* 工位统计明细表 */}
        <div className="rounded-xs border border-(--plt-hairline) bg-(--plt-surface) p-3">
          <div className="mb-2 text-xs font-semibold text-white">
            {t("ui.stats.station_table_title")}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-(--plt-hairline) text-[11px] text-(--plt-graphite)">
                  <th className="py-2 pr-3 font-medium">{t("ui.stats.col_station")}</th>
                  <th className="py-2 pr-3 font-medium">{t("ui.stats.col_compliant")}</th>
                  <th className="py-2 pr-3 font-medium">{t("ui.stats.col_non_compliant")}</th>
                  <th className="py-2 pr-3 font-medium">{t("ui.stats.col_total")}</th>
                  <th className="py-2 pr-3 font-medium">{t("ui.stats.col_rate")}</th>
                  <th className="py-2 font-medium">{t("ui.stats.col_action")}</th>
                </tr>
              </thead>
              <tbody>
                {(summary?.stations ?? []).length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-6 text-center text-(--plt-graphite)">
                      {t("ui.stats.trend_empty")}
                    </td>
                  </tr>
                ) : (
                  (summary?.stations ?? []).map((row) => {
                    const isSelected = drillStation === row.station_id;
                    return (
                      <tr
                        key={row.station_id}
                        onClick={() => {
                          if (isSelected) {
                            setDrillStation(null);
                          } else {
                            setDrillStation(row.station_id);
                            setOutcomeFilter("");
                          }
                        }}
                        className={clsx(
                          "cursor-pointer border-b border-(--plt-hairline)/50 transition-colors",
                          isSelected ? "bg-white/10" : "hover:bg-white/5",
                        )}
                      >
                        <td className="plt-mono py-2 pr-3 font-medium text-white">
                          {row.station_id}
                        </td>
                        <td className="plt-mono py-2 pr-3 text-(--plt-accent-bright)">
                          {row.compliant}
                        </td>
                        <td className="plt-mono py-2 pr-3 text-(--plt-error)">
                          {row.non_compliant}
                        </td>
                        <td className="plt-mono py-2 pr-3 text-(--plt-silver)">{row.total}</td>
                        <td className="plt-mono py-2 pr-3 text-white">
                          {row.compliance_rate.toFixed(1)}%
                        </td>
                        <td
                          className={clsx(
                            "py-2",
                            isSelected ? "font-medium text-white" : "text-(--plt-silver)",
                          )}
                        >
                          {t("ui.stats.drill_down")} →
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* 右侧挤压式事件明细面板（无遮罩，可连续点选不同工位切换） */}
      <aside
        aria-hidden={!drillStation}
        className={clsx(
          "flex h-full min-h-0 shrink-0 flex-col overflow-hidden bg-(--plt-surface) transition-[width,opacity] duration-250 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none",
          drillStation
            ? "w-[400px] border-l border-(--plt-hairline-strong) opacity-100 xl:w-[460px]"
            : "pointer-events-none w-0 border-l-0 opacity-0",
        )}
      >
        <div
          className={clsx(
            "flex h-full min-h-0 w-[400px] flex-col transition-transform duration-250 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none xl:w-[460px]",
            drillStation ? "translate-x-0" : "translate-x-3",
          )}
        >
          <div className="flex items-center justify-between border-b border-(--plt-hairline) px-4 py-3">
            <div
              key={drillStation ?? "empty"}
              className="plt-fade-in truncate text-sm font-semibold text-white"
            >
              {drillStation ? t("ui.stats.drawer_title", { station: drillStation }) : ""}
            </div>
            <button
              type="button"
              onClick={() => setDrillStation(null)}
              aria-label={t("ui.common.close")}
              className="rounded-[3px] p-1 text-(--plt-silver) hover:bg-white/10 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
          <div className="flex items-center justify-between border-b border-(--plt-hairline) px-4 py-2">
            <SegmentedTabs
              value={outcomeFilter}
              onChange={setOutcomeFilter}
              buttonClassName="px-2.5 py-1 text-[11px]"
              items={[
                { id: "", label: t("ui.stats.outcome_all") },
                { id: "compliant", label: t("ui.stats.outcome_compliant") },
                { id: "non_compliant", label: t("ui.stats.outcome_non_compliant") },
              ]}
            />
            <span className="plt-mono text-[11px] text-(--plt-graphite)">{events.length}</span>
          </div>
          <div className="flex-1 overflow-y-auto p-3 text-xs">
            {eventsLoading ? (
              <div className="plt-fade-in py-8 text-center text-(--plt-graphite)">...</div>
            ) : events.length === 0 ? (
              <div
                key={`${drillStation ?? ""}:${outcomeFilter}:empty`}
                className="plt-fade-in py-8 text-center text-(--plt-graphite)"
              >
                {t("ui.stats.no_events")}
              </div>
            ) : (
              <div key={`${drillStation ?? ""}:${outcomeFilter}`} className="plt-fade-up space-y-2">
                {events.map((ev) => (
                  <div
                    key={ev.id}
                    className="rounded-xs border border-(--plt-hairline) bg-(--plt-floor) p-2.5 transition-colors hover:border-(--plt-hairline-strong)"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={clsx(
                          "plt-mono rounded-xs px-1.5 py-0.5 text-[10px] font-medium",
                          ev.outcome === "compliant"
                            ? "bg-(--plt-accent)/25 text-(--plt-accent-bright)"
                            : "bg-(--plt-error)/20 text-(--plt-error)",
                        )}
                      >
                        {ev.outcome === "compliant"
                          ? t("ui.stats.legend_compliant")
                          : t("ui.stats.legend_non_compliant")}
                      </span>
                      <span className="plt-mono text-[10px] text-(--plt-graphite)">
                        {ev.biz_date} · {ev.shift_name} · {ev.stream_id}
                      </span>
                    </div>
                    <div className="mt-1.5 text-white">{ev.summary}</div>
                    {ev.has_snapshot && (
                      <button
                        type="button"
                        onClick={() => void openSnapshot(ev)}
                        className="mt-2 inline-flex items-center gap-1 rounded-[3px] border border-(--plt-hairline) px-2 py-0.5 text-[11px] text-(--plt-silver) hover:border-white hover:text-white"
                      >
                        <ImageIcon className="h-3 w-3" />
                        {t("ui.stats.view_snapshot")}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </aside>

      {/* 抓拍图预览弹窗 */}
      {snapshotEvent && (
        <div
          className="plt-fade-in fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4"
          onClick={(e) => {
            if (e.target === e.currentTarget) setSnapshotEvent(null);
          }}
        >
          <div className="plt-pop-in max-w-3xl rounded-sm border border-(--plt-hairline-strong) bg-(--plt-surface) p-3">
            <div className="mb-2 flex items-center justify-between gap-4 text-xs">
              <span className="font-semibold text-white">{t("ui.stats.snapshot_title")}</span>
              <button
                type="button"
                onClick={() => setSnapshotEvent(null)}
                className="rounded-[3px] p-1 text-(--plt-silver) hover:bg-white/10 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            {snapshotUrl ? (
              <img
                src={snapshotUrl}
                alt={snapshotEvent.summary}
                className="max-h-[70vh] rounded-xs"
              />
            ) : snapshotError ? (
              <div className="py-10 text-center text-xs text-(--plt-error)">{snapshotError}</div>
            ) : (
              <div className="py-10 text-center text-xs text-(--plt-graphite)">...</div>
            )}
          </div>
        </div>
      )}

      <ShiftConfigModal
        open={shiftModalOpen}
        apiBaseUrl={apiBaseUrl}
        availableStations={summary?.available_stations ?? []}
        onClose={() => setShiftModalOpen(false)}
        onSaved={() => void loadSummary()}
      />
    </div>
  );
});
