import clsx from "clsx";
import { Plus } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "../../i18n";
import type { InferenceMeta, RuleMeta, StreamItemConfig, StreamsMeta } from "../../types";
import { DynamicParamsForm } from "../DynamicParamsForm";
import { Tooltip } from "../Tooltip";

export interface RulesTabProps {
  draft: StreamItemConfig;
  meta: StreamsMeta | null;
  currentDriverMeta?: InferenceMeta;
  currentOutputMode?: "json" | "image";
  compatibleSingleRules: RuleMeta[];
  onChange: (next: StreamItemConfig) => void;
  onValidationChange?: (hasError: boolean) => void;
}

/**
 * Tab 4: 绑定推理服务实例与单流后处理规则链（自动按服务 output_mode 过滤防呆）。
 */
export function RulesTab({
  draft,
  meta,
  currentDriverMeta,
  currentOutputMode,
  compatibleSingleRules,
  onChange,
  onValidationChange,
}: RulesTabProps) {
  const { t } = useI18n();
  const [ruleErrors, setRuleErrors] = useState<Record<number, boolean>>({});
  const onValidationChangeRef = useRef(onValidationChange);
  onValidationChangeRef.current = onValidationChange;

  const handleRuleErrorChange = useCallback((idx: number, hasErr: boolean) => {
    setRuleErrors((prev) => {
      if (Boolean(prev[idx]) === hasErr) return prev;
      return { ...prev, [idx]: hasErr };
    });
  }, []);

  useEffect(() => {
    onValidationChangeRef.current?.(Object.values(ruleErrors).some(Boolean));
  }, [ruleErrors]);

  useEffect(() => {
    return () => {
      onValidationChangeRef.current?.(false);
    };
  }, []);
  const existingRules = draft.rules ?? [];
  const usedRuleNames = new Set(existingRules.map((b) => b.rule));
  const availableToAdd = compatibleSingleRules.filter((r) => !usedRuleNames.has(r.name));
  const canAddRule = availableToAdd.length > 0;

  const services = meta?.inference_services ?? [];
  const hasSelectedService =
    !draft.inference_service_id ||
    services.some((svc) => svc.service_id === draft.inference_service_id);

  return (
    <div className="space-y-4">
      <div className="space-y-1.5">
        <label
          htmlFor="rules-service-select"
          className="block font-medium text-[var(--plt-silver)]"
        >
          {t("ui.modal.inference_label")}
        </label>
        <select
          id="rules-service-select"
          value={draft.inference_service_id}
          onChange={(e) =>
            onChange({
              ...draft,
              inference_service_id: e.target.value,
            })
          }
          className="w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-2 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
        >
          {!hasSelectedService && draft.inference_service_id && (
            <option value={draft.inference_service_id}>
              {t("ui.modal.missing_service_option", { id: draft.inference_service_id })}
            </option>
          )}
          {services.map((svc) => (
            <option key={svc.service_id} value={svc.service_id}>
              {svc.name} ({svc.service_id} · {(svc.output_mode ?? "json").toUpperCase()})
            </option>
          ))}
        </select>
        <p className="text-[11px] text-[var(--plt-graphite)]">
          {currentDriverMeta?.description ? `${currentDriverMeta.description} · ` : ""}
          {t("ui.modal.inference_service_hint")}
        </p>
      </div>

      {/* 单流后处理规则链配置区 */}
      <div className="rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)]/70 p-4">
        <div className="mb-3 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="text-xs font-semibold text-[var(--plt-ink-on-dark)]">
              {t("ui.modal.rules_section_title")}
            </span>
            {currentOutputMode && (
              <span className="plt-mono rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-surface)] px-1.5 py-0 text-[10px] text-[var(--plt-silver)] uppercase">
                {currentOutputMode}
              </span>
            )}
          </div>
          <Tooltip label={canAddRule ? t("ui.modal.rules_add") : t("ui.modal.rules_all_added")}>
            <button
              type="button"
              disabled={!canAddRule}
              onClick={() => {
                const nextRule = availableToAdd[0]?.name;
                if (!nextRule) return;
                onChange({
                  ...draft,
                  rules: [...existingRules, { rule: nextRule, enabled: true, params: {} }],
                });
              }}
              className="inline-flex items-center gap-1 rounded-[3px] border border-[var(--plt-hairline-strong)] px-2 py-1 text-[11px] font-medium text-[var(--plt-ink-on-dark)] hover:border-white hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Plus className="h-3 w-3" />
              {t("ui.modal.rules_add")}
            </button>
          </Tooltip>
        </div>

        {(draft.rules ?? []).length === 0 ? (
          <p className="py-2 text-[11px] text-[var(--plt-graphite)]">{t("ui.modal.rules_empty")}</p>
        ) : (
          <div className="space-y-3">
            {(draft.rules ?? []).map((binding, rIdx) => {
              const ruleMeta = meta?.single_rules.find((r) => r.name === binding.rule);
              const isIncompatible = Boolean(
                currentOutputMode &&
                  ruleMeta &&
                  !ruleMeta.supported_modes.includes(currentOutputMode),
              );
              const dropdownRules =
                isIncompatible && ruleMeta
                  ? [ruleMeta, ...compatibleSingleRules]
                  : compatibleSingleRules;
              return (
                <div
                  key={`${binding.rule}-${rIdx}`}
                  className={clsx(
                    "space-y-2.5 rounded-[2px] border bg-[var(--plt-surface)] p-3",
                    isIncompatible
                      ? "border-[var(--plt-error)]/70"
                      : "border-[var(--plt-hairline)]",
                  )}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <select
                      aria-label={t("ui.modal.rules_section_title")}
                      value={binding.rule}
                      onChange={(e) => {
                        const nextRules = [...(draft.rules ?? [])];
                        nextRules[rIdx] = {
                          ...binding,
                          rule: e.target.value,
                          params: {},
                        };
                        onChange({ ...draft, rules: nextRules });
                      }}
                      className="min-w-[180px] flex-1 rounded-[3px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-2.5 py-1 text-xs text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
                    >
                      {dropdownRules.map((rm) => {
                        const usedByOther = existingRules.some(
                          (other, idx) => idx !== rIdx && other.rule === rm.name,
                        );
                        return (
                          <option key={rm.name} value={rm.name} disabled={usedByOther}>
                            {rm.label} ({rm.name})
                          </option>
                        );
                      })}
                    </select>
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--plt-silver)]">
                      <input
                        type="checkbox"
                        checked={binding.enabled}
                        onChange={(e) => {
                          const nextRules = [...(draft.rules ?? [])];
                          nextRules[rIdx] = {
                            ...binding,
                            enabled: e.target.checked,
                          };
                          onChange({ ...draft, rules: nextRules });
                        }}
                        className="h-3.5 w-3.5 accent-[var(--plt-accent)]"
                      />
                      {t("ui.modal.rules_enabled")}
                    </label>
                    <button
                      type="button"
                      onClick={() => {
                        const nextRules = (draft.rules ?? []).filter((_, idx) => idx !== rIdx);
                        onChange({ ...draft, rules: nextRules });
                      }}
                      className="rounded-[3px] border border-[var(--plt-error)]/40 px-2 py-0.5 text-[11px] text-[var(--plt-error)] hover:bg-[var(--plt-error)]/15"
                    >
                      {t("ui.modal.rules_remove")}
                    </button>
                  </div>
                  {isIncompatible && ruleMeta && currentOutputMode && (
                    <div className="rounded-[2px] border border-[var(--plt-error)]/50 bg-[var(--plt-error)]/15 px-2.5 py-1.5 text-[11px] text-[#ff857e]">
                      {t("ui.modal.rules_incompatible", {
                        mode: currentOutputMode,
                        supported: ruleMeta.supported_modes.join(" / "),
                      })}
                    </div>
                  )}
                  {ruleMeta?.description && (
                    <p className="text-[11px] text-[var(--plt-graphite)]">{ruleMeta.description}</p>
                  )}
                  <DynamicParamsForm
                    schema={ruleMeta?.params_schema}
                    value={binding.params}
                    onChange={(nextParams) => {
                      const nextRules = [...(draft.rules ?? [])];
                      nextRules[rIdx] = { ...binding, params: nextParams };
                      onChange({ ...draft, rules: nextRules });
                    }}
                    onValidationChange={(hasErr) => handleRuleErrorChange(rIdx, hasErr)}
                  />
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
