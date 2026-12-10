import clsx from "clsx";
import { Plus } from "lucide-react";
import { useI18n } from "../../i18n";
import type { StreamItemConfig, StreamSummary } from "../../types";

export interface CameraSidebarProps {
  streams: StreamSummary[];
  newDraftIds: string[];
  draftsById: Record<string, StreamItemConfig>;
  dirtyIds: Record<string, boolean>;
  selectedId: string;
  onSelect: (id: string) => void;
  onAddNew: () => void;
}

/**
 * 摄像头列表侧边栏（占 20%）：展示已持久化摄像头运行态与未保存新增草稿卡片。
 */
export function CameraSidebar({
  streams,
  newDraftIds,
  draftsById,
  dirtyIds,
  selectedId,
  onSelect,
  onAddNew,
}: CameraSidebarProps) {
  const { t } = useI18n();

  return (
    <aside className="flex min-h-0 w-64 shrink-0 flex-col border-r border-[var(--plt-hairline)] bg-[var(--plt-floor)] p-3 xl:w-auto">
      <button
        type="button"
        onClick={onAddNew}
        className="mb-3 inline-flex w-full items-center justify-center gap-1.5 rounded-[4px] border border-dashed border-[var(--plt-hairline-strong)] bg-transparent px-3 py-2 text-xs font-semibold text-[var(--plt-ink-on-dark)] transition-colors hover:border-white hover:bg-white/5"
      >
        <Plus className="h-3.5 w-3.5" />
        {t("ui.modal.add_camera")}
      </button>

      <div className="flex-1 space-y-1.5 overflow-y-auto">
        {streams.map((item) => {
          const active = selectedId === item.stream_id;
          const isDirty = Boolean(dirtyIds[item.stream_id]);
          const displayName = draftsById[item.stream_id]?.name ?? item.name;
          const displayService =
            draftsById[item.stream_id]?.inference_service_id ?? item.inference_service_id;
          return (
            <button
              key={item.stream_id}
              type="button"
              onClick={() => onSelect(item.stream_id)}
              className={clsx(
                "w-full rounded-[2px] border px-3 py-2 text-left transition-colors",
                active
                  ? "border-white bg-[var(--plt-surface)]"
                  : isDirty
                    ? "border-[var(--plt-warning)]/60 bg-[var(--plt-surface)]/60 hover:border-[var(--plt-warning)]"
                    : "border-[var(--plt-hairline)] bg-[var(--plt-surface)]/40 hover:border-[var(--plt-hairline-strong)]",
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-xs font-medium text-[var(--plt-ink-on-dark)]">
                  {displayName}
                </span>
                <div className="flex shrink-0 items-center gap-1.5">
                  {isDirty && (
                    <span className="plt-mono rounded-[2px] border border-[var(--plt-warning)]/50 bg-[var(--plt-warning)]/15 px-1 text-[9px] font-semibold text-[var(--plt-warning)]">
                      {t("ui.modal.unsaved_badge")}
                    </span>
                  )}
                  {item.state === "RUNNING" ? (
                    <span className="h-2 w-2 rounded-full bg-[var(--plt-accent-bright)]" />
                  ) : item.enabled === false || item.state === "STOPPED" ? (
                    <span className="inline-flex items-center gap-1 text-[10px] text-[var(--plt-graphite)]">
                      <span className="h-2 w-2 rounded-full bg-[var(--plt-graphite)]" />
                      {t("ui.modal.status_stopped")}
                    </span>
                  ) : item.state === "ERROR" ? (
                    <span className="inline-flex items-center gap-1 text-[10px] text-[var(--plt-error)]">
                      <span className="h-2 w-2 rounded-full bg-[var(--plt-error)]" />
                      {t("ui.modal.status_error")}
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 text-[10px] font-medium text-[var(--plt-warning)]">
                      <span className="relative flex h-2 w-2">
                        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[var(--plt-warning)] opacity-75" />
                        <span className="relative inline-flex h-2 w-2 rounded-full bg-[var(--plt-warning)]" />
                      </span>
                      {t("ui.modal.status_syncing")}
                    </span>
                  )}
                </div>
              </div>
              <div className="plt-mono mt-0.5 truncate text-[10px] text-[var(--plt-graphite)]">
                {item.stream_id} / {displayService}
              </div>
            </button>
          );
        })}

        {newDraftIds.map((tempKey) => {
          const item = draftsById[tempKey];
          if (!item) return null;
          const active = selectedId === tempKey;
          return (
            <button
              key={tempKey}
              type="button"
              onClick={() => onSelect(tempKey)}
              className={clsx(
                "w-full rounded-[2px] border border-dashed px-3 py-2 text-left transition-colors",
                active
                  ? "border-white bg-[var(--plt-surface)]"
                  : "border-[var(--plt-accent-bright)]/70 bg-[var(--plt-accent)]/15 hover:border-[var(--plt-accent-bright)]",
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-xs font-medium text-[var(--plt-ink-on-dark)]">
                  {item.name || item.stream_id}
                </span>
                <span className="plt-mono shrink-0 rounded-[2px] border border-[var(--plt-accent-bright)]/60 bg-[var(--plt-accent)]/30 px-1 text-[9px] font-semibold text-[#9ad9bc]">
                  {t("ui.modal.new_badge")}
                </span>
              </div>
              <div className="plt-mono mt-0.5 truncate text-[10px] text-[var(--plt-graphite)]">
                {item.stream_id} / {item.inference_service_id}
              </div>
            </button>
          );
        })}
      </div>
    </aside>
  );
}
