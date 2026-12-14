import clsx from "clsx";
import { ArrowUpRight, Loader2, Radio, RotateCcw, Save, Trash2 } from "lucide-react";
import type { ReactNode } from "react";
import { useI18n } from "../i18n";

export interface FeedbackMessage {
  type: "ok" | "err";
  text: string;
}

export interface ConfigSplitLayoutProps {
  /** 步骤索引徽章，如 /01、/02、/03 */
  step: string;
  icon: ReactNode;
  title: string;
  tag: string;
  subtitle: string;
  dirty?: boolean;
  dirtyLabel?: string;
  headerActions?: ReactNode;
  sidebar: ReactNode;
  centerHeader?: ReactNode;
  loading?: boolean;
  loadingText?: string;
  error?: string | null;
  empty?: boolean;
  emptyText?: string;
  children: ReactNode;
  inspector?: ReactNode;
  feedback?: FeedbackMessage | null;
  feedbackNode?: ReactNode;
  onDelete?: () => void;
  deleteLabel?: string;
  deleteDisabled?: boolean;
  onReset?: () => void;
  resetLabel?: string;
  resetDisabled?: boolean;
  onSave?: () => void;
  saveLabel?: string;
  saveDisabled?: boolean;
  saving?: boolean;
  footerExtra?: ReactNode;
}

/**
 * 三栏配置工作区通用布局外壳（Palantir Gotham 暗色战术风）：
 * 统一承载顶栏（步骤徽章、标题、脏状态徽标、扩展操作）、20% 左侧列表、46% 中央表单+粘性底栏、34% 右侧实时检查器。
 */
export function ConfigSplitLayout({
  step,
  icon,
  title,
  tag,
  subtitle,
  dirty = false,
  dirtyLabel,
  headerActions,
  sidebar,
  centerHeader,
  loading = false,
  loadingText,
  error,
  empty = false,
  emptyText,
  children,
  inspector,
  feedback,
  feedbackNode,
  onDelete,
  deleteLabel,
  deleteDisabled = false,
  onReset,
  resetLabel,
  resetDisabled = false,
  onSave,
  saveLabel,
  saveDisabled = false,
  saving = false,
  footerExtra,
}: ConfigSplitLayoutProps) {
  const { t } = useI18n();
  const hasFooter = Boolean(
    onDelete || onReset || onSave || feedback || feedbackNode || footerExtra,
  );

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-(--plt-surface)">
      {/* 工作区顶栏 */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-(--plt-hairline) px-6 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            <span className="plt-mono text-[11px] text-(--plt-graphite)">{step}</span>
            <span className="text-(--plt-silver)">{icon}</span>
            <h2 className="text-sm font-semibold text-(--plt-ink-on-dark)">{title}</h2>
            <span className="plt-mono text-[10px] tracking-[0.06em] text-(--plt-graphite) uppercase">
              {tag}
            </span>
            {dirty && (
              <span
                className="inline-flex items-center gap-1 rounded-xs border border-(--plt-warning)/50 bg-(--plt-warning)/10 px-1.5 py-0.5 text-[10px] text-(--plt-warning)"
                aria-live="polite"
              >
                <span className="h-1.5 w-1.5 rounded-full bg-(--plt-warning)" />
                {dirtyLabel && <span className="plt-mono">{dirtyLabel}</span>}
              </span>
            )}
          </div>
          <p className="mt-0.5 text-[11px] text-(--plt-graphite)">{subtitle}</p>
        </div>
        {headerActions && <div className="flex items-center gap-2">{headerActions}</div>}
      </div>

      {/* 三栏主体 */}
      <div
        className={clsx(
          "flex min-h-0 flex-1 overflow-hidden xl:grid",
          inspector
            ? "xl:grid-cols-[minmax(240px,20%)_minmax(480px,46%)_minmax(340px,34%)]"
            : "xl:grid-cols-[minmax(240px,20%)_1fr]",
        )}
      >
        {sidebar}

        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-(--plt-surface)">
          {centerHeader}
          <div className="flex-1 overflow-y-auto px-6 py-5 text-xs">
            {loading ? (
              <div className="flex h-full items-center justify-center text-(--plt-silver)">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                {loadingText ?? t("ui.modal.loading_config")}
              </div>
            ) : error ? (
              <div className="rounded-xs border border-(--plt-error)/45 bg-(--plt-error)/10 px-4 py-3 text-xs text-(--plt-error)">
                {error}
              </div>
            ) : empty ? (
              <div className="flex h-full items-center justify-center text-(--plt-graphite)">
                {emptyText}
              </div>
            ) : (
              children
            )}
          </div>

          {hasFooter && (
            <div className="border-t border-(--plt-hairline) bg-(--plt-floor) px-6 py-3">
              <div className="flex w-full items-center justify-between gap-3">
                <div className="min-w-0 flex-1 text-xs">
                  {feedbackNode ??
                    (feedback && (
                      <span
                        className={clsx(
                          "truncate",
                          feedback.type === "ok"
                            ? "text-(--plt-accent-bright)"
                            : "text-(--plt-error)",
                        )}
                      >
                        {feedback.text}
                      </span>
                    ))}
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {footerExtra}
                  {onReset && (
                    <button
                      type="button"
                      disabled={saving || resetDisabled}
                      onClick={onReset}
                      className="inline-flex items-center gap-1.5 rounded-sm border border-(--plt-hairline-strong) bg-transparent px-3 py-1.5 text-xs font-medium text-(--plt-silver) hover:border-white hover:text-white disabled:opacity-50"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      {resetLabel}
                    </button>
                  )}
                  {onDelete && (
                    <button
                      type="button"
                      disabled={saving || deleteDisabled}
                      onClick={onDelete}
                      className="inline-flex items-center gap-1.5 rounded-sm border border-(--plt-error)/50 bg-(--plt-error)/10 px-3 py-1.5 text-xs font-medium text-(--plt-error) hover:bg-(--plt-error)/20 disabled:opacity-50"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      {deleteLabel ?? t("ui.modal.delete")}
                    </button>
                  )}
                  {onSave && (
                    <button
                      type="button"
                      disabled={saving || saveDisabled}
                      onClick={onSave}
                      className={clsx(
                        "inline-flex items-center gap-1.5 rounded-sm px-4 py-1.5 text-xs font-semibold text-(--plt-surface) disabled:opacity-50",
                        dirty
                          ? "bg-white hover:bg-[#e6e6e6]"
                          : "border border-(--plt-hairline-strong) bg-white/90 hover:bg-white",
                      )}
                    >
                      {saving ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Save className="h-3.5 w-3.5" />
                      )}
                      {saveLabel}
                    </button>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>

        {inspector}
      </div>
    </div>
  );
}

/** 左侧实体列表容器（20% 栏） */
export function ConfigSidebar({ action, children }: { action: ReactNode; children: ReactNode }) {
  return (
    <aside className="flex min-h-0 w-64 shrink-0 flex-col border-r border-(--plt-hairline) bg-(--plt-floor) p-3 xl:w-auto">
      {action}
      <div className="flex-1 space-y-1.5 overflow-y-auto">{children}</div>
    </aside>
  );
}

/** 右侧实时检查器容器（34% 栏） */
export function ConfigInspector({
  title,
  notice,
  children,
}: {
  title: string;
  notice?: string;
  children: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <aside className="hidden min-h-0 flex-col border-l border-(--plt-hairline) bg-(--plt-floor) xl:flex">
      <div className="border-b border-(--plt-hairline) px-4 py-3">
        <div className="plt-mono flex items-center gap-2 text-[10px] tracking-[0.08em] text-(--plt-accent-bright) uppercase">
          <Radio className="h-3 w-3" />
          {t("ui.inspector.header")}
        </div>
        <div className="mt-0.5 text-xs font-semibold text-white">{title}</div>
      </div>
      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        {children}
        {notice && (
          <div className="rounded-xs border border-(--plt-accent)/50 bg-(--plt-accent)/10 p-3 text-[11px] leading-relaxed text-[#9ad9bc]">
            {notice}
          </div>
        )}
      </div>
    </aside>
  );
}

/** Inspector 关联摄像头快捷跳转条目 */
export function InspectorCameraLink({
  name,
  meta,
  running,
  onClick,
}: {
  name: string;
  meta: string;
  running: boolean;
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="group flex w-full items-center justify-between gap-2 rounded-xs border border-(--plt-hairline) bg-(--plt-surface) px-3 py-2 text-left transition-colors hover:border-white/50"
    >
      <div className="min-w-0">
        <div className="flex items-center gap-1.5">
          <span
            className={clsx(
              "h-1.5 w-1.5 shrink-0 rounded-full",
              running ? "bg-(--plt-accent-bright)" : "bg-(--plt-graphite)",
            )}
          />
          <span className="truncate text-xs font-medium text-white">{name}</span>
        </div>
        <div className="plt-mono mt-0.5 truncate text-[10px] text-(--plt-graphite)">{meta}</div>
      </div>
      <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-(--plt-graphite) transition-colors group-hover:text-white" />
    </button>
  );
}

/** 表单字段标签容器 */
export function ConfigField({
  htmlFor,
  label,
  hint,
  children,
}: {
  htmlFor: string;
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div className="space-y-1">
      <label htmlFor={htmlFor} className="block font-medium text-(--plt-silver)">
        {label}
      </label>
      {children}
      {hint && <p className="text-[11px] text-(--plt-graphite)">{hint}</p>}
    </div>
  );
}

/** 左侧实体列表项按钮 */
export function ConfigListItem({
  active,
  danger = false,
  title,
  enabled,
  badge,
  subtitle,
  rightBadge,
  rightBadgeActive = false,
  onClick,
}: {
  active: boolean;
  danger?: boolean;
  title: string;
  enabled: boolean;
  badge?: string;
  subtitle: string;
  rightBadge?: string;
  rightBadgeActive?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={clsx(
        "w-full rounded-xs border px-3 py-2 text-left transition-colors",
        danger
          ? "border-(--plt-error) bg-(--plt-error)/10"
          : active
            ? "border-white bg-(--plt-surface)"
            : "border-(--plt-hairline) bg-(--plt-surface)/40 hover:border-(--plt-hairline-strong)",
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="truncate text-xs font-medium text-white">{title}</span>
        <div className="flex shrink-0 items-center gap-1.5">
          {badge && (
            <span className="plt-mono rounded-xs border border-(--plt-hairline) bg-(--plt-floor) px-1 text-[9px] text-(--plt-silver) uppercase">
              {badge}
            </span>
          )}
          <span
            className={clsx(
              "h-2 w-2 shrink-0 rounded-full",
              enabled ? "bg-(--plt-accent-bright)" : "bg-(--plt-graphite)",
            )}
          />
        </div>
      </div>
      <div className="mt-1 flex items-center justify-between gap-2">
        <span className="plt-mono truncate text-[10px] text-(--plt-graphite)">{subtitle}</span>
        {rightBadge && (
          <span
            className={clsx(
              "plt-mono shrink-0 rounded-xs px-1 text-[9px]",
              rightBadgeActive
                ? "border border-(--plt-accent) bg-(--plt-accent)/25 text-[#9ad9bc]"
                : "border border-(--plt-hairline) bg-(--plt-floor) text-(--plt-graphite)",
            )}
          >
            {rightBadge}
          </span>
        )}
      </div>
    </button>
  );
}

/** 表单参数分组卡片 */
export function ConfigParamsCard({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded-xs border border-(--plt-hairline) bg-(--plt-floor)/70 p-4">
      <div className="mb-3 text-xs font-semibold text-white">{title}</div>
      {children}
    </div>
  );
}

/** 启用开关卡片 */
export function ConfigToggleCard({
  title,
  description,
  checked,
  onChange,
}: {
  title: string;
  description: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-center justify-between rounded-xs border border-(--plt-hairline) bg-(--plt-floor) px-3 py-2.5">
      <div>
        <div className="font-medium text-white">{title}</div>
        <div className="text-[11px] text-(--plt-graphite)">{description}</div>
      </div>
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="h-4 w-4 accent-(--plt-accent)"
      />
    </label>
  );
}
