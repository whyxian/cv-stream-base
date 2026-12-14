import clsx from "clsx";
import { CheckCircle2, Cpu, Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { useI18n } from "../i18n";
import { fetchInferenceServices, saveInferenceServices } from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { InferenceMeta, InferenceServiceConfig, RuleMeta } from "../types";
import {
  ConfigCenterState,
  ConfigField,
  ConfigFooter,
  ConfigHeader,
  ConfigInspector,
  ConfigListItem,
  ConfigParamsCard,
  ConfigSidebar,
  ConfigSplitLayout,
  ConfigToggleCard,
  type FeedbackMessage,
  InspectorCameraLink,
} from "./ConfigSplitLayout";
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

const INPUT_CLS =
  "w-full rounded-sm border border-(--plt-hairline-strong) bg-(--plt-floor) px-3 py-1.5 text-white outline-none focus:border-white";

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
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [hasJsonError, setHasJsonError] = useState(false);
  const [feedback, setFeedback] = useState<FeedbackMessage | null>(null);

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setFeedback(null);
    void (async () => {
      try {
        const items = await fetchInferenceServices(apiBaseUrl);
        if (cancelled) return;
        setServices(items);
        const idx = initialServiceId
          ? items.findIndex((s) => s.service_id === initialServiceId)
          : -1;
        setSelectedIdx(Math.max(0, idx));
        setDirty(false);
      } catch (err) {
        if (!cancelled) {
          setFeedback({ type: "err", text: err instanceof Error ? err.message : String(err) });
        }
      } finally {
        if (!cancelled) setLoading(false);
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
    while (existingIds.has(`svc_algo_${String(nextIdx).padStart(2, "0")}`)) nextIdx += 1;
    const defaultDriver =
      driverMetas.find((d) => d.name === "http_json")?.name ?? driverMetas[0]?.name ?? "http_json";
    const driverMeta = driverMetas.find((d) => d.name === defaultDriver);
    setServices((prev) => [
      ...prev,
      {
        service_id: `svc_algo_${String(nextIdx).padStart(2, "0")}`,
        name: t("ui.modal.service_default_name", { index: nextIdx }),
        driver: defaultDriver,
        enabled: true,
        params: {},
        output_mode: driverMeta?.output_mode ?? "json",
      },
    ]);
    setSelectedIdx(services.length);
    setDirty(true);
    setFeedback(null);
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
      if (!sid) return setFeedback({ type: "err", text: t("ui.modal.service_id") });
      if (seenIds.has(sid)) {
        return setFeedback({ type: "err", text: t("ui.modal.service_duplicate_id", { id: sid }) });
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
      setFeedback({ type: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <ConfigSplitLayout
        header={
          <ConfigHeader
            step="/01"
            icon={<Cpu className="h-4 w-4" />}
            title={t("ui.nav.services")}
            tag={t("ui.nav.services_tag")}
            subtitle={t("ui.nav.services_desc")}
            dirty={dirty}
          />
        }
        footer={
          <ConfigFooter
            feedback={feedback}
            dirty={dirty}
            saving={saving}
            onDelete={currentService ? () => setConfirmDeleteOpen(true) : undefined}
            onSave={() => void handleSave()}
            saveLabel={t("ui.modal.service_save")}
            saveDisabled={hasJsonError || hasInvalidService}
          />
        }
        sidebar={
          <ConfigSidebar
            action={
              <button
                type="button"
                onClick={handleAdd}
                className="mb-3 inline-flex w-full items-center justify-center gap-1.5 rounded-sm border border-dashed border-(--plt-hairline-strong) bg-transparent px-3 py-2 text-xs font-semibold text-white transition-colors hover:border-white hover:bg-white/5"
              >
                <Plus className="h-3.5 w-3.5" />
                {t("ui.modal.service_add")}
              </button>
            }
          >
            {services.map((item, idx) => {
              const mode =
                driverMetas.find((d) => d.name === item.driver)?.output_mode ?? item.output_mode;
              const boundCount = streams.filter(
                (s) => s.inference_service_id === item.service_id,
              ).length;
              return (
                <ConfigListItem
                  key={idx}
                  active={idx === selectedIdx}
                  title={item.name || item.service_id}
                  enabled={item.enabled}
                  badge={mode}
                  subtitle={`${item.service_id} / ${item.driver}`}
                  rightBadge={t("ui.nav.bound_cams_badge", { count: boundCount })}
                  rightBadgeActive={boundCount > 0}
                  onClick={() => setSelectedIdx(idx)}
                />
              );
            })}
          </ConfigSidebar>
        }
        inspector={
          <ConfigInspector
            title={t("ui.inspector.service_topology")}
            notice={currentService ? t("ui.inspector.service_hot_swap") : undefined}
          >
            {currentService && (
              <>
                <div className="space-y-2">
                  <div className="plt-mono text-[10px] tracking-[0.06em] text-(--plt-graphite) uppercase">
                    {t("ui.inspector.bound_cameras", { count: boundStreams.length })}
                  </div>
                  {boundStreams.length === 0 ? (
                    <div className="rounded-xs border border-(--plt-hairline) bg-(--plt-surface)/60 p-3 text-[11px] leading-relaxed text-(--plt-graphite)">
                      {t("ui.inspector.no_bound_cameras")}
                    </div>
                  ) : (
                    <div className="space-y-1.5">
                      {boundStreams.map((st) => (
                        <InspectorCameraLink
                          key={st.stream_id}
                          name={st.name}
                          meta={`${st.stream_id} · ${st.out_fps.toFixed(1)} FPS · ${st.avg_algo_ms.toFixed(0)}ms`}
                          running={st.state === "RUNNING"}
                          onClick={() => onJumpToCamera?.(st.stream_id)}
                        />
                      ))}
                    </div>
                  )}
                </div>

                <div className="space-y-2">
                  <div className="plt-mono text-[10px] tracking-[0.06em] text-(--plt-graphite) uppercase">
                    {t("ui.inspector.compatible_rules", { mode: currentMode.toUpperCase() })}
                  </div>
                  <div className="space-y-1.5">
                    {singleRuleMetas.map((rm) => {
                      const ok = rm.supported_modes.includes(currentMode);
                      return (
                        <div
                          key={rm.name}
                          className={clsx(
                            "flex items-center justify-between gap-2 rounded-xs border px-2.5 py-1.5",
                            ok
                              ? "border-(--plt-accent)/70 bg-(--plt-accent)/15 text-white"
                              : "border-(--plt-hairline) bg-(--plt-surface)/40 text-(--plt-graphite)",
                          )}
                        >
                          <div className="min-w-0">
                            <div className="truncate text-[11px] font-medium">{rm.label}</div>
                            <div className="plt-mono text-[10px] opacity-75">{rm.name}</div>
                          </div>
                          {ok && (
                            <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-(--plt-accent-bright)" />
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              </>
            )}
          </ConfigInspector>
        }
      >
        <ConfigCenterState
          loading={loading}
          empty={!currentService}
          emptyText={t("ui.modal.service_empty")}
        >
          {currentService && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <ConfigField htmlFor="svc-id-input" label={t("ui.modal.service_id")}>
                  <input
                    id="svc-id-input"
                    value={currentService.service_id}
                    onChange={(e) =>
                      updateCurrent({ ...currentService, service_id: e.target.value.trim() })
                    }
                    className={clsx("plt-mono", INPUT_CLS)}
                  />
                </ConfigField>
                <ConfigField htmlFor="svc-name-input" label={t("ui.modal.service_name")}>
                  <input
                    id="svc-name-input"
                    value={currentService.name}
                    onChange={(e) => updateCurrent({ ...currentService, name: e.target.value })}
                    className={INPUT_CLS}
                  />
                </ConfigField>
              </div>

              <ConfigField
                htmlFor="svc-driver-select"
                label={t("ui.modal.service_driver")}
                hint={currentDriverMeta?.description}
              >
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
                  className="w-full rounded-sm border border-(--plt-hairline-strong) bg-(--plt-floor) px-3 py-2 text-white outline-none focus:border-white"
                >
                  {driverMetas.map((dm) => (
                    <option key={dm.name} value={dm.name}>
                      {dm.label} ({dm.name} · {dm.output_mode.toUpperCase()})
                    </option>
                  ))}
                </select>
              </ConfigField>

              <ConfigParamsCard title={t("ui.modal.service_params_title")}>
                <DynamicParamsForm
                  schema={currentDriverMeta?.params_schema}
                  value={currentService.params}
                  onChange={(nextParams) =>
                    updateCurrent({ ...currentService, params: nextParams })
                  }
                  onValidationChange={setHasJsonError}
                />
              </ConfigParamsCard>

              <ConfigToggleCard
                title={t("ui.modal.service_enable_title")}
                description={t("ui.modal.service_enable_desc")}
                checked={currentService.enabled}
                onChange={(checked) => updateCurrent({ ...currentService, enabled: checked })}
              />
            </div>
          )}
        </ConfigCenterState>
      </ConfigSplitLayout>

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
    </>
  );
}
