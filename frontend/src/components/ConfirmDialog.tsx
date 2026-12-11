import { AlertTriangle, X } from "lucide-react";
import type React from "react";
import { useEffect, useId, useRef } from "react";
import { useI18n } from "../i18n";

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  variant?: "default" | "danger";
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * Palantir Gotham 暗色战术风格的异步确认弹窗，替代阻塞主线程的原生 window.confirm。
 */
export const ConfirmDialog: React.FC<ConfirmDialogProps> = ({
  open,
  title,
  message,
  confirmLabel,
  cancelLabel,
  variant = "default",
  onConfirm,
  onCancel,
}) => {
  const { t } = useI18n();
  const titleId = useId();
  const descId = useId();
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!open) return;
    // 默认聚焦取消按钮，防止误触 Enter 确认危险操作
    cancelBtnRef.current?.focus();

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, onCancel]);

  if (!open) return null;

  const isDanger = variant === "danger";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={descId}
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onCancel();
        }
      }}
    >
      <div className="w-full max-w-md rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-surface)] shadow-2xl">
        <div className="flex items-center justify-between border-b border-[var(--plt-hairline)] px-4 py-3">
          <div className="flex items-center gap-2">
            {isDanger && <AlertTriangle className="h-4 w-4 text-[var(--plt-error)]" />}
            <h2
              id={titleId}
              className="text-sm font-semibold tracking-tight text-[var(--plt-ink-on-dark)]"
            >
              {title}
            </h2>
          </div>
          <button
            type="button"
            onClick={onCancel}
            aria-label={t("ui.common.close")}
            className="rounded-[3px] p-1 text-[var(--plt-silver)] transition hover:bg-[var(--plt-surface-elevated)] hover:text-[var(--plt-ink-on-dark)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="px-4 py-4">
          <p id={descId} className="text-xs leading-relaxed text-[var(--plt-silver)]">
            {message}
          </p>
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-4 py-3">
          <button
            ref={cancelBtnRef}
            type="button"
            onClick={onCancel}
            className="rounded-[3px] border border-[var(--plt-hairline)] bg-transparent px-3 py-1.5 text-xs font-medium text-[var(--plt-silver)] transition hover:border-[var(--plt-hairline-strong)] hover:text-[var(--plt-ink-on-dark)]"
          >
            {cancelLabel ?? t("ui.common.cancel")}
          </button>
          <button
            type="button"
            onClick={onConfirm}
            className={`rounded-[3px] px-3 py-1.5 text-xs font-semibold transition ${
              isDanger
                ? "bg-[var(--plt-error)] text-[var(--plt-ink-on-dark)] hover:bg-[#e6352b]"
                : "bg-[var(--plt-accent)] text-[var(--plt-ink-on-dark)] hover:bg-[var(--plt-accent-bright)]"
            }`}
          >
            {confirmLabel ?? t("ui.common.confirm")}
          </button>
        </div>
      </div>
    </div>
  );
};
