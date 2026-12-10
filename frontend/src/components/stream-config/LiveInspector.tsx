import clsx from "clsx";
import { ArrowUpRight, Radio } from "lucide-react";
import { useI18n } from "../../i18n";
import type { InferenceServiceConfig, StreamItemConfig, StreamSummary } from "../../types";
import { StreamPlayer } from "../StreamPlayer";

export interface LiveInspectorProps {
  selectedId: string;
  isCreating: boolean;
  draft: StreamItemConfig;
  currentLiveSummary: StreamSummary | null;
  currentService?: InferenceServiceConfig;
  enabledRulesCount: number;
  onJumpToService?: (serviceId: string) => void;
}

/**
 * 右侧实时检查器（占 34%）：WebRTC 实时预览小窗 + 管线实时指标 + 绑定服务直达。
 */
export function LiveInspector({
  selectedId,
  isCreating,
  draft,
  currentLiveSummary,
  currentService,
  enabledRulesCount,
  onJumpToService,
}: LiveInspectorProps) {
  const { t } = useI18n();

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
        {isCreating ? (
          <div className="flex aspect-video w-full items-center justify-center rounded-[2px] border border-dashed border-[var(--plt-hairline)] bg-[var(--plt-surface)]/60 p-4 text-center text-[11px] leading-relaxed text-[var(--plt-graphite)]">
            {t("ui.inspector.preview_unsaved")}
          </div>
        ) : (
          <StreamPlayer streamId={selectedId} compact className="aspect-video w-full shrink-0" />
        )}

        {/* 管线实时指标卡 */}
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
            <div className="flex items-center justify-between">
              <span className="text-[var(--plt-graphite)]">
                {t("ui.inspector.metric_resolution")}
              </span>
              <span className="plt-mono text-[var(--plt-ink-on-dark)]">
                {draft.width}×{draft.height}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-[var(--plt-graphite)]">{t("ui.inspector.metric_rules")}</span>
              <span className="plt-mono text-[var(--plt-ink-on-dark)]">{enabledRulesCount}</span>
            </div>
          </div>
        </div>

        {/* 绑定推理服务卡片（支持一键跳转到 /01 推理服务池） */}
        <div className="space-y-2 rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-surface)] p-3">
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
          <div className="plt-mono flex items-center gap-2 text-[10px] text-[var(--plt-graphite)]">
            <span>{draft.inference_service_id}</span>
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
