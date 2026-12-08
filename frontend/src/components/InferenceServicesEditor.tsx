import { useEffect, useState } from "react";
import { ArrowUpRight, Loader2, Plus, Save, SlidersHorizontal, Trash2, X } from "lucide-react";
import clsx from "clsx";
import { useI18n } from "../i18n";
import { fetchInferenceServices, saveInferenceServices } from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { InferenceMeta, InferenceServiceConfig, RuleMeta } from "../types";
import { DynamicParamsForm } from "./DynamicParamsForm";

export interface InferenceServicesEditorProps {
  driverMetas: InferenceMeta[];
  singleRuleMetas?: RuleMeta[];
  initialServiceId?: string | null;
  onJumpToCamera?: (streamId: string) => void;
  onSaved?: () => void;
}

/**
 * 推理服务池（方案 2：全宽战术总览表 + 右侧 640px 滑出编辑抽屉）：
 * 主视图满屏盘点所有算法节点的协议驱动、输出模式、绑定摄像头数与运行状态；
 * 点击任意行或「新增」在右侧滑出固定 640px 抽屉编辑参数，保存后零断流热切换。
 */
export function InferenceServicesEditor({
  driverMetas,
  initialServiceId,
  onJumpToCamera,
  onSaved,
}: InferenceServicesEditorProps) {
  const { t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);

  const [services, setServices] = useState<InferenceServiceConfig[]>([]);
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [feedback, setFeedback] = useState<{ type: "ok" | "err"; text: string } | null>(null);

  // 1) 挂载时从后端加载当前 SQLite 持久化的全部推理服务实例
  useEffect(() => {
    setLoading(true);
    setFeedback(null);
    void (async () => {
      try {
        const items = await fetchInferenceServices(apiBaseUrl);
        setServices(items);
        if (initialServiceId) {
          const targetIdx = items.findIndex((s) => s.service_id === initialServiceId);
          setSelectedIdx(targetIdx >= 0 ? targetIdx : null);
        } else {
          setSelectedIdx(null);
        }
        setDirty(false);
      } catch (err) {
        setFeedback({
          type: "err",
          text: err instanceof Error ? err.message : String(err),
        });
      } finally {
        setLoading(false);
      }
    })();
  }, [apiBaseUrl, initialServiceId]);

  // Esc 收起抽屉
  useEffect(() => {
    if (selectedIdx === null) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSelectedIdx(null);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [selectedIdx]);

  const currentService = selectedIdx !== null ? (services[selectedIdx] ?? null) : null;
  const currentDriverMeta = currentService
    ? driverMetas.find((m) => m.name === currentService.driver)
    : undefined;

  const updateCurrent = (next: InferenceServiceConfig) => {
    if (selectedIdx === null) return;
    setServices((prev) => prev.map((s, i) => (i === selectedIdx ? next : s)));
    setDirty(true);
  };

  const handleAdd = () => {
    const nextIdx = services.length + 1;
    const defaultDriver =
      driverMetas.find((d) => d.name === "http_json")?.name ??
      driverMetas[0]?.name ??
      "http_json";
    const driverMeta = driverMetas.find((d) => d.name === defaultDriver);
    const created: InferenceServiceConfig = {
      service_id: `svc_algo_${String(nextIdx).padStart(2, "0")}`,
      name: t("ui.modal.service_default_name", { index: nextIdx }),
      driver: defaultDriver,
      enabled: true,
      params: {},
      output_mode: driverMeta?.output_mode ?? "json",
    };
    setServices((prev) => [...prev, created]);
    setSelectedIdx(services.length);
    setDirty(true);
    setFeedback(null);
  };

  const handleRemove = () => {
    if (selectedIdx === null || !currentService) return;
    const next = services.filter((_, i) => i !== selectedIdx);
    setServices(next);
    setSelectedIdx(null);
    setDirty(true);
  };

  const handleSave = async () => {
    setSaving(true);
    setFeedback(null);
    try {
      const saved = await saveInferenceServices(apiBaseUrl, services);
      setServices(saved);
      setDirty(false);
      setFeedback({
        type: "ok",
        text: t("ui.modal.service_feedback_saved", { count: saved.length }),
      });
      onSaved?.();
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden bg-[#141619]">
      {/* 工具栏：新增服务 + 未保存变更快捷保存条 */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#aaaaaa]/20 bg-[#141619] px-6 py-2.5">
        <div className="flex items-center gap-3 text-xs">
          {dirty && (
            <span className="plt-mono rounded-[2px] border border-[#d4a017]/60 bg-[#d4a017]/15 px-2 py-0.5 text-[11px] text-[#f5d061]">
              {t("ui.table.unsaved_banner")}
            </span>
          )}
          {feedback && (
            <span
              className={clsx(
                "text-xs",
                feedback.type === "ok" ? "text-[#3d8b68]" : "text-[#ff4136]",
              )}
            >
              {feedback.text}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          {dirty && (
            <button
              type="button"
              disabled={saving}
              onClick={() => void handleSave()}
              className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#3d8b68] bg-[#2b5945] px-3 py-1.5 text-xs font-semibold text-white hover:bg-[#356d55] disabled:opacity-50"
            >
              {saving ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              {t("ui.modal.service_save")}
            </button>
          )}
          <button
            type="button"
            onClick={handleAdd}
            className="inline-flex items-center gap-1.5 rounded-[4px] bg-white px-3 py-1.5 text-xs font-semibold text-[#1e2124] hover:bg-[#e6e6e6]"
          >
            <Plus className="h-3.5 w-3.5" />
            {t("ui.modal.service_add")}
          </button>
        </div>
      </div>

      {/* 全宽战术总览表 */}
      <div className="flex-1 overflow-auto">
        {loading ? (
          <div className="flex h-full items-center justify-center text-xs text-[#aaaaaa]">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            {t("ui.modal.loading_config")}
          </div>
        ) : services.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-[#767676]">
            {t("ui.modal.service_empty")}
          </div>
        ) : (
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 z-10 border-b border-[#aaaaaa]/25 bg-[#1e2124]">
              <tr className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                <th className="px-6 py-2.5 font-medium">{t("ui.table.col_id")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_name")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_driver")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_mode")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_bound")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_status")}</th>
                <th className="px-6 py-2.5 text-right font-medium">{t("ui.table.col_action")}</th>
              </tr>
            </thead>
            <tbody>
              {services.map((item, idx) => {
                const active = idx === selectedIdx;
                const mode =
                  driverMetas.find((d) => d.name === item.driver)?.output_mode ??
                  item.output_mode ??
                  "json";
                const bound = streams.filter((s) => s.inference_service_id === item.service_id);
                return (
                  <tr
                    key={`${item.service_id}-${idx}`}
                    onClick={() => setSelectedIdx(idx)}
                    className={clsx(
                      "cursor-pointer border-b border-[#aaaaaa]/15 transition-colors",
                      active ? "bg-[#1e2124]" : "hover:bg-[#1e2124]/70",
                    )}
                  >
                    <td className="plt-mono px-6 py-3 font-medium text-white">
                      <span
                        className={clsx(
                          "inline-block border-l-2 pl-2.5",
                          active ? "border-[#3d8b68]" : "border-transparent",
                        )}
                      >
                        {item.service_id}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-medium text-white">{item.name || "--"}</td>
                    <td className="plt-mono px-4 py-3 text-[#aaaaaa]">{item.driver}</td>
                    <td className="px-4 py-3">
                      <span className="plt-mono rounded-[2px] border border-[#aaaaaa]/30 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa] uppercase">
                        {mode}
                      </span>
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={clsx(
                            "plt-mono rounded-[2px] px-1.5 py-0.5 text-[10px]",
                            bound.length > 0
                              ? "border border-[#2b5945] bg-[#2b5945]/25 text-[#9ad9bc]"
                              : "border border-[#aaaaaa]/20 bg-[#141619] text-[#767676]",
                          )}
                        >
                          {t("ui.nav.bound_cams_badge", { count: bound.length })}
                        </span>
                        {bound.map((st) => (
                          <button
                            key={st.stream_id}
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              onJumpToCamera?.(st.stream_id);
                            }}
                            className="plt-mono inline-flex items-center gap-0.5 rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa] hover:border-white hover:text-white"
                          >
                            {st.stream_id}
                            <ArrowUpRight className="h-2.5 w-2.5" />
                          </button>
                        ))}
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <span className="plt-mono inline-flex items-center gap-1.5 text-[11px]">
                        <span
                          className={clsx(
                            "h-2 w-2 rounded-full",
                            item.enabled ? "bg-[#3d8b68]" : "bg-[#767676]",
                          )}
                        />
                        <span className={item.enabled ? "text-[#9ad9bc]" : "text-[#767676]"}>
                          {item.enabled ? "ONLINE" : "DISABLED"}
                        </span>
                      </span>
                    </td>
                    <td className="px-6 py-3 text-right">
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          setSelectedIdx(idx);
                        }}
                        className="inline-flex items-center gap-1 rounded-[3px] border border-[#aaaaaa]/30 px-2.5 py-1 text-[11px] text-[#aaaaaa] hover:border-white hover:text-white"
                      >
                        <SlidersHorizontal className="h-3 w-3" />
                        {t("ui.table.edit")}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* 右侧 640px 滑出编辑抽屉 */}
      {currentService && (
        <>
          <div
            onClick={() => setSelectedIdx(null)}
            className="absolute inset-0 z-20 bg-black/45"
          />
          <aside className="absolute inset-y-0 right-0 z-30 flex w-full max-w-[640px] flex-col border-l border-[#aaaaaa]/35 bg-[#1e2124] shadow-[-12px_0_32px_rgba(0,0,0,0.65)]">
            <div className="flex items-center justify-between gap-3 border-b border-[#aaaaaa]/25 bg-[#141619] px-5 py-3.5">
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold text-white">
                  {currentService.name || currentService.service_id}
                </div>
                <div className="plt-mono mt-0.5 text-[11px] text-[#767676]">
                  {currentService.service_id} · {currentService.driver}
                </div>
              </div>
              <button
                type="button"
                aria-label={t("ui.table.drawer_close")}
                onClick={() => setSelectedIdx(null)}
                className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 space-y-4 overflow-y-auto p-5 text-xs">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1">
                  <label className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.service_id")}
                  </label>
                  <input
                    value={currentService.service_id}
                    onChange={(e) =>
                      updateCurrent({ ...currentService, service_id: e.target.value.trim() })
                    }
                    className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
                <div className="space-y-1">
                  <label className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.service_name")}
                  </label>
                  <input
                    value={currentService.name}
                    onChange={(e) => updateCurrent({ ...currentService, name: e.target.value })}
                    className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
              </div>

              <div className="space-y-1">
                <label className="block font-medium text-[#aaaaaa]">
                  {t("ui.modal.service_driver")}
                </label>
                <select
                  value={currentService.driver}
                  onChange={(e) => {
                    const nextDriver = e.target.value;
                    const nextMeta = driverMetas.find((d) => d.name === nextDriver);
                    updateCurrent({
                      ...currentService,
                      driver: nextDriver,
                      output_mode: nextMeta?.output_mode ?? "json",
                      params: {},
                    });
                  }}
                  className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-2 text-white outline-none focus:border-white"
                >
                  {driverMetas.map((dm) => (
                    <option key={dm.name} value={dm.name}>
                      {dm.label} ({dm.name} · {dm.output_mode.toUpperCase()})
                    </option>
                  ))}
                </select>
                {currentDriverMeta?.description && (
                  <p className="text-[11px] text-[#767676]">{currentDriverMeta.description}</p>
                )}
              </div>

              <div className="rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619]/70 p-4">
                <div className="mb-3 text-xs font-semibold text-white">
                  {t("ui.modal.service_params_title")}
                </div>
                <DynamicParamsForm
                  schema={currentDriverMeta?.params_schema}
                  value={currentService.params}
                  onChange={(nextParams) =>
                    updateCurrent({ ...currentService, params: nextParams })
                  }
                />
              </div>

              <label className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2.5">
                <div>
                  <div className="font-medium text-white">{t("ui.modal.service_enable_title")}</div>
                  <div className="text-[11px] text-[#767676]">
                    {t("ui.modal.service_enable_desc")}
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={currentService.enabled}
                  onChange={(e) =>
                    updateCurrent({ ...currentService, enabled: e.target.checked })
                  }
                  className="h-4 w-4 accent-[#2b5945]"
                />
              </label>
            </div>

            <div className="flex items-center justify-between gap-3 border-t border-[#aaaaaa]/25 bg-[#141619] px-5 py-3">
              <div className="min-w-0 flex-1 text-xs">
                {feedback && (
                  <span
                    className={clsx(
                      "truncate",
                      feedback.type === "ok" ? "text-[#3d8b68]" : "text-[#ff4136]",
                    )}
                  >
                    {feedback.text}
                  </span>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <button
                  type="button"
                  disabled={saving}
                  onClick={handleRemove}
                  className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#ff4136]/50 bg-[#ff4136]/10 px-3 py-1.5 text-xs font-medium text-[#ff4136] hover:bg-[#ff4136]/20 disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  {t("ui.modal.delete")}
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSave()}
                  className={clsx(
                    "inline-flex items-center gap-1.5 rounded-[4px] px-4 py-1.5 text-xs font-semibold disabled:opacity-50",
                    dirty
                      ? "bg-white text-[#1e2124] hover:bg-[#e6e6e6]"
                      : "border border-[#aaaaaa]/40 bg-white/90 text-[#1e2124] hover:bg-white",
                  )}
                >
                  {saving ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Save className="h-3.5 w-3.5" />
                  )}
                  {t("ui.modal.service_save")}
                </button>
              </div>
            </div>
          </aside>
        </>
      )}
    </div>
  );
}
