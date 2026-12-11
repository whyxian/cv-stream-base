import clsx from "clsx";
import { ArrowUpRight, CheckCircle2, Loader2, Plus, Radio, Save, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useI18n } from "../i18n";
import { fetchInferenceServices, saveInferenceServices } from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { InferenceMeta, InferenceServiceConfig, RuleMeta } from "../types";
import { ConfirmDialog } from "./ConfirmDialog";
import { DynamicParamsForm } from "./DynamicParamsForm";

export interface InferenceServicesEditorProps {
  driverMetas: InferenceMeta[];
  singleRuleMetas?: RuleMeta[];
  initialServiceId?: string | null;
  onJumpToCamera?: (streamId: string) => void;
  onSaved?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}

/**
 * 推理服务实例管理面板（Palantir Gotham 暗色战术风）：
 * 1 个服务 = 1 个确定端点与共享连接池（严格算力与故障隔离）；
 * 支持新增/编辑/删除推理服务，保存后零断流热切换底层客户端，无需重启摄像头。
 */
export function InferenceServicesEditor({
  driverMetas,
  singleRuleMetas = [],
  initialServiceId,
  onJumpToCamera,
  onSaved,
  onDirtyChange,
}: InferenceServicesEditorProps) {
  const { t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);

  const [services, setServices] = useState<InferenceServiceConfig[]>([]);
  const [selectedIdx, setSelectedIdx] = useState<number>(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [hasJsonError, setHasJsonError] = useState(false);
  const [feedback, setFeedback] = useState<{ type: "ok" | "err"; text: string } | null>(null);

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  // 1) 挂载时从后端加载当前 SQLite 持久化的全部推理服务实例
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setFeedback(null);
    void (async () => {
      try {
        const items = await fetchInferenceServices(apiBaseUrl);
        if (cancelled) return;
        setServices(items);
        const targetIdx = initialServiceId
          ? items.findIndex((s) => s.service_id === initialServiceId)
          : -1;
        setSelectedIdx(Math.max(0, targetIdx));
        setDirty(false);
      } catch (err) {
        if (cancelled) return;
        setFeedback({
          type: "err",
          text: err instanceof Error ? err.message : String(err),
        });
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [apiBaseUrl, initialServiceId]);

  const currentService = services[selectedIdx] ?? null;
  const currentDriverMeta = currentService
    ? driverMetas.find((m) => m.name === currentService.driver)
    : undefined;
  const currentMode = currentDriverMeta?.output_mode ?? currentService?.output_mode ?? "json";
  const boundStreams = currentService
    ? streams.filter((s) => s.inference_service_id === currentService.service_id)
    : [];

  const updateCurrent = (next: InferenceServiceConfig) => {
    setServices((prev) => prev.map((s, i) => (i === selectedIdx ? next : s)));
    setDirty(true);
  };

  const handleAdd = () => {
    const existingIds = new Set(services.map((s) => s.service_id));
    let nextIdx = services.length + 1;
    while (existingIds.has(`svc_algo_${String(nextIdx).padStart(2, "0")}`)) {
      nextIdx += 1;
    }
    const defaultDriver =
      driverMetas.find((d) => d.name === "http_json")?.name ?? driverMetas[0]?.name ?? "http_json";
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
    if (!currentService) return;
    setConfirmDeleteOpen(true);
  };

  const executeRemove = () => {
    setConfirmDeleteOpen(false);
    if (!currentService) return;
    const next = services.filter((_, i) => i !== selectedIdx);
    setServices(next);
    setSelectedIdx(Math.max(0, Math.min(selectedIdx, next.length - 1)));
    setDirty(true);
  };

  const hasInvalidService = services.some((s) => !s.service_id.trim());

  const handleSave = async () => {
    setFeedback(null);
    const seenIds = new Set<string>();
    for (const svc of services) {
      const sid = svc.service_id.trim();
      if (!sid) {
        setFeedback({
          type: "err",
          text: t("ui.modal.service_id"),
        });
        return;
      }
      if (seenIds.has(sid)) {
        setFeedback({
          type: "err",
          text: t("ui.modal.service_duplicate_id", { id: sid }),
        });
        return;
      }
      seenIds.add(sid);
    }

    setSaving(true);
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
    <div className="flex min-h-0 flex-1 overflow-hidden xl:grid xl:grid-cols-[minmax(240px,20%)_minmax(480px,46%)_minmax(340px,34%)]">
      {/* 左侧推理服务列表（占 20%） */}
      <aside className="flex min-h-0 w-64 shrink-0 flex-col border-r border-[#aaaaaa]/20 bg-[#141619] p-3 xl:w-auto">
        <button
          type="button"
          onClick={handleAdd}
          className="mb-3 inline-flex w-full items-center justify-center gap-1.5 rounded-[4px] border border-dashed border-[#aaaaaa]/45 bg-transparent px-3 py-2 text-xs font-semibold text-white transition-colors hover:border-white hover:bg-white/5"
        >
          <Plus className="h-3.5 w-3.5" />
          {t("ui.modal.service_add")}
        </button>

        <div className="flex-1 space-y-1.5 overflow-y-auto">
          {services.map((item, idx) => {
            const active = idx === selectedIdx;
            const mode =
              driverMetas.find((d) => d.name === item.driver)?.output_mode ?? item.output_mode;
            const boundCount = streams.filter(
              (s) => s.inference_service_id === item.service_id,
            ).length;
            return (
              <button
                key={idx}
                type="button"
                onClick={() => setSelectedIdx(idx)}
                className={clsx(
                  "w-full rounded-[2px] border px-3 py-2 text-left transition-colors",
                  active
                    ? "border-white bg-[#1e2124]"
                    : "border-[#aaaaaa]/20 bg-[#1e2124]/40 hover:border-[#aaaaaa]/50",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-medium text-white">
                    {item.name || item.service_id}
                  </span>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {mode && (
                      <span className="plt-mono rounded-[2px] border border-[#aaaaaa]/30 bg-[#141619] px-1 text-[9px] text-[#aaaaaa] uppercase">
                        {mode}
                      </span>
                    )}
                    <span
                      className={clsx(
                        "h-2 w-2 rounded-full",
                        item.enabled ? "bg-[#3d8b68]" : "bg-[#767676]",
                      )}
                    />
                  </div>
                </div>
                <div className="mt-1 flex items-center justify-between gap-2">
                  <span className="plt-mono truncate text-[10px] text-[#767676]">
                    {item.service_id} / {item.driver}
                  </span>
                  <span
                    className={clsx(
                      "plt-mono shrink-0 rounded-[2px] px-1 text-[9px]",
                      boundCount > 0
                        ? "border border-[#2b5945] bg-[#2b5945]/25 text-[#9ad9bc]"
                        : "border border-[#aaaaaa]/20 bg-[#141619] text-[#767676]",
                    )}
                  >
                    {t("ui.nav.bound_cams_badge", { count: boundCount })}
                  </span>
                </div>
              </button>
            );
          })}
        </div>
      </aside>

      {/* 中央主表单与底部保存条（占 46%） */}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-[#1e2124]">
        <div className="flex-1 overflow-y-auto px-6 py-5 text-xs">
          {loading ? (
            <div className="flex h-full items-center justify-center text-[#aaaaaa]">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              {t("ui.modal.loading_config")}
            </div>
          ) : !currentService ? (
            <div className="flex h-full items-center justify-center text-[#767676]">
              {t("ui.modal.service_empty")}
            </div>
          ) : (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1">
                  <label htmlFor="svc-id-input" className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.service_id")}
                  </label>
                  <input
                    id="svc-id-input"
                    value={currentService.service_id}
                    onChange={(e) =>
                      updateCurrent({ ...currentService, service_id: e.target.value.trim() })
                    }
                    className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="svc-name-input" className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.service_name")}
                  </label>
                  <input
                    id="svc-name-input"
                    value={currentService.name}
                    onChange={(e) => updateCurrent({ ...currentService, name: e.target.value })}
                    className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
              </div>

              <div className="space-y-1">
                <label htmlFor="svc-driver-select" className="block font-medium text-[#aaaaaa]">
                  {t("ui.modal.service_driver")}
                </label>
                <select
                  id="svc-driver-select"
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
                  onValidationChange={setHasJsonError}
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
                  onChange={(e) => updateCurrent({ ...currentService, enabled: e.target.checked })}
                  className="h-4 w-4 accent-[#2b5945]"
                />
              </label>
            </div>
          )}
        </div>

        {/* 底部操作条 */}
        <div className="border-t border-[#aaaaaa]/20 bg-[#141619] px-6 py-3">
          <div className="flex w-full items-center justify-between gap-3">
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
              {currentService && (
                <button
                  type="button"
                  disabled={saving}
                  onClick={handleRemove}
                  className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#ff4136]/50 bg-[#ff4136]/10 px-3 py-1.5 text-xs font-medium text-[#ff4136] hover:bg-[#ff4136]/20 disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  {t("ui.modal.delete")}
                </button>
              )}
              <button
                type="button"
                disabled={saving || hasJsonError || hasInvalidService}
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
        </div>
      </div>

      {/* 右侧实时检查器（占 34%）：节点拓扑、已绑定摄像头实时状态与兼容规则清单 */}
      <aside className="hidden min-h-0 flex-col border-l border-[#aaaaaa]/20 bg-[#141619] xl:flex">
        <div className="border-b border-[#aaaaaa]/20 px-4 py-3">
          <div className="plt-mono flex items-center gap-2 text-[10px] tracking-[0.08em] text-[#3d8b68] uppercase">
            <Radio className="h-3 w-3" />
            {t("ui.inspector.header")}
          </div>
          <div className="mt-0.5 text-xs font-semibold text-white">
            {t("ui.inspector.service_topology")}
          </div>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
          {currentService && (
            <>
              {/* 绑定到此服务的摄像头实时列表 */}
              <div className="space-y-2">
                <div className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                  {t("ui.inspector.bound_cameras", { count: boundStreams.length })}
                </div>
                {boundStreams.length === 0 ? (
                  <div className="rounded-[2px] border border-[#aaaaaa]/20 bg-[#1e2124]/60 p-3 text-[11px] leading-relaxed text-[#767676]">
                    {t("ui.inspector.no_bound_cameras")}
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {boundStreams.map((st) => (
                      <button
                        key={st.stream_id}
                        type="button"
                        onClick={() => onJumpToCamera?.(st.stream_id)}
                        className="group flex w-full items-center justify-between gap-2 rounded-[2px] border border-[#aaaaaa]/20 bg-[#1e2124] px-3 py-2 text-left transition-colors hover:border-white/50"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <span
                              className={clsx(
                                "h-1.5 w-1.5 shrink-0 rounded-full",
                                st.state === "RUNNING" ? "bg-[#3d8b68]" : "bg-[#d4a017]",
                              )}
                            />
                            <span className="truncate text-xs font-medium text-white">
                              {st.name}
                            </span>
                          </div>
                          <div className="plt-mono mt-0.5 text-[10px] text-[#767676]">
                            {st.stream_id} · {st.out_fps.toFixed(1)} FPS ·{" "}
                            {st.avg_algo_ms.toFixed(0)}ms
                          </div>
                        </div>
                        <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-[#767676] transition-colors group-hover:text-white" />
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* 兼容的单流规则清单 */}
              <div className="space-y-2">
                <div className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                  {t("ui.inspector.compatible_rules", { mode: currentMode.toUpperCase() })}
                </div>
                <div className="space-y-1.5">
                  {singleRuleMetas.map((rm) => {
                    const ok = rm.supported_modes.includes(currentMode);
                    return (
                      <div
                        key={rm.name}
                        className={clsx(
                          "flex items-center justify-between gap-2 rounded-[2px] border px-2.5 py-1.5",
                          ok
                            ? "border-[#2b5945]/70 bg-[#2b5945]/15 text-white"
                            : "border-[#aaaaaa]/15 bg-[#1e2124]/40 text-[#767676]",
                        )}
                      >
                        <div className="min-w-0">
                          <div className="truncate text-[11px] font-medium">{rm.label}</div>
                          <div className="plt-mono text-[10px] opacity-75">{rm.name}</div>
                        </div>
                        {ok && <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-[#3d8b68]" />}
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* 零重启热切换提示 */}
              <div className="rounded-[2px] border border-[#2b5945]/50 bg-[#2b5945]/10 p-3 text-[11px] leading-relaxed text-[#9ad9bc]">
                {t("ui.inspector.service_hot_swap")}
              </div>
            </>
          )}
        </div>
      </aside>

      <ConfirmDialog
        open={confirmDeleteOpen && currentService !== null}
        title={t("ui.modal.delete")}
        message={t("ui.modal.confirm_delete_service", {
          name: currentService ? currentService.name || currentService.service_id : "",
        })}
        variant="danger"
        onCancel={() => setConfirmDeleteOpen(false)}
        onConfirm={executeRemove}
      />
    </div>
  );
}
