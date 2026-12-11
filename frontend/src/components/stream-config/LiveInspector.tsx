import clsx from "clsx";
import { AlertTriangle, ArrowUpRight, Radio, Workflow } from "lucide-react";
import { useI18n } from "../../i18n";
import type {
  InferenceServiceConfig,
  RuleMeta,
  RuleStateSnapshot,
  StateMachineSpec,
  StreamItemConfig,
  StreamSummary,
  StreamsMeta,
} from "../../types";
import { StreamPlayer } from "../StreamPlayer";
import { RuleStateSvgGraph } from "../workflow/RuleStateSvgGraph";

export interface LiveInspectorProps {
  selectedId: string;
  isCreating: boolean;
  isDirty?: boolean;
  draft: StreamItemConfig;
  savedConfig?: StreamItemConfig | null;
  meta?: StreamsMeta | null;
  currentLiveSummary: StreamSummary | null;
  currentService?: InferenceServiceConfig;
  enabledRulesCount: number;
  onJumpToService?: (serviceId: string) => void;
}

/**
 * 右侧实时检查器（占 34%）：
 * - 上方始终锚定线上真实运行态（LIVE WebRTC 画面 + 实时帧率 + 线上状态机进度条），不因改草稿扰动生产管线；
 * - 中间草稿有未保存修改时，明确亮起琥珀色待生效提示、展示 LIVE -> DRAFT 差异，并对新选状态机规则提供静态拓扑预览。
 */
export function LiveInspector({
  selectedId,
  isCreating,
  isDirty = false,
  draft,
  savedConfig = null,
  meta = null,
  currentLiveSummary,
  currentService,
  enabledRulesCount,
  onJumpToService,
}: LiveInspectorProps) {
  const { t } = useI18n();

  const formatResolution = (w: number | null | undefined, h: number | null | undefined) =>
    w != null && h != null ? `${w}×${h}` : t("ui.inspector.auto_keep");

  const savedResolution = savedConfig
    ? formatResolution(savedConfig.width, savedConfig.height)
    : null;
  const draftResolution = formatResolution(draft.width, draft.height);
  const resolutionChanged = Boolean(savedResolution && savedResolution !== draftResolution);

  const savedEnabledRulesCount = savedConfig
    ? (savedConfig.rules ?? []).filter((r) => r.enabled).length
    : null;
  const rulesCountChanged =
    savedEnabledRulesCount !== null && savedEnabledRulesCount !== enabledRulesCount;

  const savedServiceId = savedConfig?.inference_service_id ?? null;
  const serviceChanged = Boolean(savedServiceId && savedServiceId !== draft.inference_service_id);

  // 找出草稿中已启用、带状态机拓扑但尚未在线上配置生效的规则，提供静态拓扑预览
  const savedActiveRuleNames = new Set(
    (savedConfig?.rules ?? []).filter((r) => r.enabled).map((r) => r.rule),
  );
  const pendingFsmPreviews: Array<{ ruleMeta: RuleMeta; spec: StateMachineSpec }> = [];
  if (meta) {
    for (const binding of draft.rules ?? []) {
      if (!binding.enabled) continue;
      if (!isCreating && savedActiveRuleNames.has(binding.rule)) continue;
      const ruleMeta = meta.single_rules.find((r) => r.name === binding.rule);
      if (ruleMeta?.state_machine) {
        pendingFsmPreviews.push({ ruleMeta, spec: ruleMeta.state_machine });
      }
    }
  }

  return (
    <aside className="hidden min-h-0 flex-col border-l border-[var(--plt-hairline)] bg-[var(--plt-floor)] xl:flex">
      <div className="border-b border-[var(--plt-hairline)] px-4 py-3">
        <div className="plt-mono flex items-center gap-2 text-[10px] tracking-[0.08em] text-[var(--plt-accent-bright)] uppercase">
          <Radio className="h-3 w-3" />
          {t("ui.inspector.header")}
        </div>
        <div className="mt-0.5 text-xs font-semibold text-[var(--plt-ink-on-dark)]">
          {t("ui.inspector.camera_preview")}
        </div>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        {isDirty && !isCreating && (
          <div className="flex items-start gap-2 rounded-[2px] border border-[#d4a017]/50 bg-[#d4a017]/12 px-2.5 py-2 text-[11px] leading-snug text-[#d4a017]">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{t("ui.inspector.draft_pending_banner")}</span>
          </div>
        )}

        {isCreating ? (
          <div className="flex aspect-video w-full items-center justify-center rounded-[2px] border border-dashed border-[var(--plt-hairline)] bg-[var(--plt-surface)]/60 p-4 text-center text-[11px] leading-relaxed text-[var(--plt-graphite)]">
            {t("ui.inspector.preview_unsaved")}
          </div>
        ) : (
          <StreamPlayer streamId={selectedId} compact className="aspect-video w-full shrink-0" />
        )}

        {/* 管线实时指标卡（LIVE 与 DRAFT 差异显式区分） */}
        <div className="space-y-2 rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-surface)] p-3">
          <div className="plt-mono text-[10px] tracking-[0.06em] text-[var(--plt-graphite)] uppercase">
            {t("ui.inspector.pipeline_metrics")}
          </div>
          <div className="space-y-1.5 text-[11px]">
            <div className="flex items-center justify-between">
              <span className="text-[var(--plt-graphite)]">{t("ui.inspector.metric_state")}</span>
              <span
                className={clsx(
                  "plt-mono font-medium",
                  currentLiveSummary?.state === "RUNNING"
                    ? "text-[var(--plt-accent-bright)]"
                    : "text-[var(--plt-warning)]",
                )}
              >
                {currentLiveSummary?.state ?? (isCreating ? "DRAFT" : "STOPPED")}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-[var(--plt-graphite)]">{t("ui.inspector.metric_fps")}</span>
              <span className="plt-mono text-[var(--plt-ink-on-dark)]">
                {currentLiveSummary
                  ? `${currentLiveSummary.out_fps.toFixed(1)} FPS · ${currentLiveSummary.avg_algo_ms.toFixed(0)}ms`
                  : "--"}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[var(--plt-graphite)]">
                {t("ui.inspector.metric_resolution")}
              </span>
              <span className="plt-mono text-[var(--plt-ink-on-dark)]">
                {resolutionChanged ? (
                  <>
                    <span className="text-[var(--plt-graphite)]">{savedResolution}</span>
                    <span className="mx-1 text-[#d4a017]">→</span>
                    <span className="text-[#d4a017]">{draftResolution}</span>
                  </>
                ) : (
                  draftResolution
                )}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[var(--plt-graphite)]">{t("ui.inspector.metric_rules")}</span>
              <span className="plt-mono text-[var(--plt-ink-on-dark)]">
                {rulesCountChanged ? (
                  <>
                    <span className="text-[var(--plt-graphite)]">{savedEnabledRulesCount}</span>
                    <span className="mx-1 text-[#d4a017]">→</span>
                    <span className="text-[#d4a017]">{enabledRulesCount}</span>
                  </>
                ) : (
                  enabledRulesCount
                )}
              </span>
            </div>
          </div>
        </div>

        {/* 草稿中新勾选的状态机规则：静态拓扑结构预览（待保存生效） */}
        {pendingFsmPreviews.length > 0 && (
          <div className="space-y-2.5 rounded-[2px] border border-[#d4a017]/40 bg-[var(--plt-surface)] p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="plt-mono inline-flex items-center gap-1.5 text-[10px] tracking-[0.06em] text-[#d4a017] uppercase">
                <Workflow className="h-3 w-3" />
                {t("ui.inspector.fsm_draft_preview")}
              </span>
              <span className="rounded-[2px] border border-[#d4a017]/40 bg-[#d4a017]/15 px-1.5 py-0.5 text-[9px] text-[#d4a017]">
                {t("ui.inspector.fsm_pending_badge")}
              </span>
            </div>
            {pendingFsmPreviews.map(({ ruleMeta, spec }) => {
              const previewSnap: RuleStateSnapshot = {
                state_key: `preview:${selectedId}:${ruleMeta.name}`,
                scope: "single",
                owner_id: selectedId,
                rule_name: ruleMeta.name,
                rule_label_key: ruleMeta.name,
                stream_ids: [selectedId],
                current_state: "",
                visited_states: [],
                status: "idle",
                entered_at: 0,
                updated_at: 0,
                cycle_count: 0,
                detail: "",
                detail_key: null,
                detail_params: {},
              };
              return (
                <div key={ruleMeta.name} className="space-y-1.5">
                  <div className="text-[11px] font-medium text-[var(--plt-ink-on-dark)]">
                    {ruleMeta.label}
                  </div>
                  <div className="rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] p-2">
                    <RuleStateSvgGraph spec={spec} snapshot={previewSnap} />
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* 绑定推理服务卡片（支持一键跳转到 /01 推理服务池） */}
        <div
          className={clsx(
            "space-y-2 rounded-[2px] border bg-[var(--plt-surface)] p-3",
            serviceChanged ? "border-[#d4a017]/50" : "border-[var(--plt-hairline)]",
          )}
        >
          <div className="flex items-center justify-between">
            <span className="plt-mono text-[10px] tracking-[0.06em] text-[var(--plt-graphite)] uppercase">
              {t("ui.inspector.metric_service")}
            </span>
            {onJumpToService && draft.inference_service_id && (
              <button
                type="button"
                onClick={() => onJumpToService(draft.inference_service_id)}
                className="inline-flex items-center gap-0.5 text-[10px] text-[#9ad9bc] hover:text-white"
              >
                {t("ui.inspector.jump_service")}
                <ArrowUpRight className="h-3 w-3" />
              </button>
            )}
          </div>
          <div className="text-xs font-medium text-[var(--plt-ink-on-dark)]">
            {currentService?.name ?? draft.inference_service_id}
          </div>
          <div className="plt-mono flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--plt-graphite)]">
            {serviceChanged ? (
              <>
                <span>{savedServiceId}</span>
                <span className="text-[#d4a017]">→</span>
                <span className="text-[#d4a017]">{draft.inference_service_id}</span>
              </>
            ) : (
              <span>{draft.inference_service_id}</span>
            )}
            {currentService?.output_mode && (
              <span className="rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-1 text-[9px] text-[var(--plt-silver)] uppercase">
                {currentService.output_mode}
              </span>
            )}
          </div>
        </div>
      </div>
    </aside>
  );
}
