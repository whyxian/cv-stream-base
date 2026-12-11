import clsx from "clsx";
import { AlertTriangle, ArrowUpRight, Loader2, Plus, Radio, Save, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useI18n } from "../i18n";
import { fetchMultiStreamRules, saveMultiStreamRules } from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { MultiStreamRuleConfig, RuleMeta } from "../types";
import { ConfirmDialog } from "./ConfirmDialog";
import { DynamicParamsForm } from "./DynamicParamsForm";
import { Tooltip } from "./Tooltip";

export interface MultiRulesEditorProps {
  multiRuleMetas: RuleMeta[];
  onJumpToCamera?: (streamId: string) => void;
  onDirtyChange?: (dirty: boolean) => void;
}

/**
 * 跨摄像头联动规则可视化配置面板（Palantir Gotham 暗色战术风）：
 * 支持新增/编辑/删除多摄像头联合规则、勾选参与摄像头、Schema 驱动参数表单及 SQLite 实时热重载（不中断视频流）。
 */
export function MultiRulesEditor({
  multiRuleMetas,
  onJumpToCamera,
  onDirtyChange,
}: MultiRulesEditorProps) {
  const { t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);

  const [rules, setRules] = useState<MultiStreamRuleConfig[]>([]);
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

  // 1) 挂载时从后端加载当前 SQLite 持久化的全部跨摄像头联动规则
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setFeedback(null);
    void (async () => {
      try {
        const items = await fetchMultiStreamRules(apiBaseUrl);
        if (cancelled) return;
        setRules(items);
        setSelectedIdx(0);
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
  }, [apiBaseUrl]);

  const currentRule = rules[selectedIdx] ?? null;
  const currentRuleMeta = currentRule
    ? multiRuleMetas.find((m) => m.name === currentRule.rule)
    : undefined;

  const updateCurrent = (next: MultiStreamRuleConfig) => {
    setRules((prev) => prev.map((r, i) => (i === selectedIdx ? next : r)));
    setDirty(true);
  };

  const comboKeyOf = (r: Pick<MultiStreamRuleConfig, "rule" | "stream_ids">) =>
    `${r.rule}::${[...new Set(r.stream_ids)].sort().join(",")}`;

  // 检测重复的 rule_id 或重复的 (规则类型 + 摄像头集合) 组合
  const duplicateIndexSet = (() => {
    const dupes = new Set<number>();
    const idMap = new Map<string, number>();
    const comboMap = new Map<string, number>();
    rules.forEach((r, idx) => {
      const rid = r.rule_id.trim();
      if (rid) {
        const prevId = idMap.get(rid);
        if (prevId !== undefined) {
          dupes.add(prevId);
          dupes.add(idx);
        } else {
          idMap.set(rid, idx);
        }
      }
      if (r.stream_ids.length >= 2) {
        const key = comboKeyOf(r);
        const prevCombo = comboMap.get(key);
        if (prevCombo !== undefined) {
          dupes.add(prevCombo);
          dupes.add(idx);
        } else {
          comboMap.set(key, idx);
        }
      }
    });
    return dupes;
  })();

  // 自动寻找一个尚未被占用的 (规则类型 + 2路摄像头) 组合；若全部组合均已占用则禁止继续新增
  const nextAvailablePreset = (() => {
    const usedCombos = new Set(rules.map(comboKeyOf));
    const allIds = streams.map((s) => s.stream_id);
    if (allIds.length < 2 || multiRuleMetas.length === 0) return null;
    for (const rm of multiRuleMetas) {
      for (let i = 0; i < allIds.length; i += 1) {
        for (let j = i + 1; j < allIds.length; j += 1) {
          const pair = [allIds[i], allIds[j]];
          if (!usedCombos.has(comboKeyOf({ rule: rm.name, stream_ids: pair }))) {
            return { rule: rm.name, stream_ids: pair };
          }
        }
      }
      // 超过 2 路摄像头时也检查全量组合（如 3 路全选）
      if (allIds.length > 2 && !usedCombos.has(comboKeyOf({ rule: rm.name, stream_ids: allIds }))) {
        return { rule: rm.name, stream_ids: allIds };
      }
    }
    return null;
  })();

  // 2) 在左侧列表追加一条新的跨摄像头联动规则并自动选择未占用的摄像头组合
  const handleAdd = () => {
    if (!nextAvailablePreset) return;
    let seq = rules.length + 1;
    const existingIds = new Set(rules.map((r) => r.rule_id));
    while (existingIds.has(`co_alert_${String(seq).padStart(2, "0")}`)) {
      seq += 1;
    }
    const created: MultiStreamRuleConfig = {
      rule_id: `co_alert_${String(seq).padStart(2, "0")}`,
      name: t("ui.modal.multi_default_name", { index: seq }),
      rule: nextAvailablePreset.rule,
      stream_ids: nextAvailablePreset.stream_ids,
      enabled: true,
      params: {},
    };
    setRules((prev) => [...prev, created]);
    setSelectedIdx(rules.length);
    setDirty(true);
    setFeedback(null);
  };

  const handleRemove = () => {
    if (!currentRule) return;
    setConfirmDeleteOpen(true);
  };

  const executeRemove = () => {
    setConfirmDeleteOpen(false);
    if (!currentRule) return;
    const next = rules.filter((_, i) => i !== selectedIdx);
    setRules(next);
    setSelectedIdx(Math.max(0, Math.min(selectedIdx, next.length - 1)));
    setDirty(true);
  };

  const toggleStreamId = (sid: string) => {
    if (!currentRule) return;
    const exists = currentRule.stream_ids.includes(sid);
    const nextIds = exists
      ? currentRule.stream_ids.filter((id) => id !== sid)
      : [...currentRule.stream_ids, sid];
    updateCurrent({ ...currentRule, stream_ids: nextIds });
  };

  const hasInvalidRule = rules.some((r) => !r.rule_id.trim() || r.stream_ids.length < 2);

  // 3) 保存全量跨摄像头规则至 SQLite 并热重载全局 RuleCoordinator（零视频中断）
  const handleSave = async () => {
    setFeedback(null);
    for (const r of rules) {
      if (!r.rule_id.trim()) {
        setFeedback({ type: "err", text: t("ui.modal.multi_rule_id") });
        return;
      }
      if (r.stream_ids.length < 2) {
        setFeedback({ type: "err", text: t("ui.inspector.multi_need_two") });
        return;
      }
    }
    setSaving(true);
    try {
      const saved = await saveMultiStreamRules(apiBaseUrl, rules);
      setRules(saved);
      setDirty(false);
      setFeedback({
        type: "ok",
        text: t("ui.modal.multi_feedback_saved", { count: saved.length }),
      });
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
      {/* 左侧跨摄像头联动规则列表（占 20%） */}
      <aside className="flex min-h-0 w-64 shrink-0 flex-col border-r border-[#aaaaaa]/20 bg-[#141619] p-3 xl:w-auto">
        <Tooltip
          label={nextAvailablePreset ? t("ui.modal.multi_add") : t("ui.modal.multi_all_added")}
          align="left"
        >
          <button
            type="button"
            disabled={!nextAvailablePreset}
            onClick={handleAdd}
            className="mb-3 inline-flex w-full items-center justify-center gap-1.5 rounded-[4px] border border-dashed border-[#aaaaaa]/45 bg-transparent px-3 py-2 text-xs font-semibold text-white transition-colors hover:border-white hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <Plus className="h-3.5 w-3.5" />
            {t("ui.modal.multi_add")}
          </button>
        </Tooltip>

        <div className="flex-1 space-y-1.5 overflow-y-auto">
          {rules.map((item, idx) => {
            const active = idx === selectedIdx;
            const hasConflict = duplicateIndexSet.has(idx);
            return (
              <button
                key={idx}
                type="button"
                onClick={() => setSelectedIdx(idx)}
                className={clsx(
                  "w-full rounded-[2px] border px-3 py-2 text-left transition-colors",
                  hasConflict
                    ? "border-[#ff4136] bg-[#ff4136]/10"
                    : active
                      ? "border-white bg-[#1e2124]"
                      : "border-[#aaaaaa]/20 bg-[#1e2124]/40 hover:border-[#aaaaaa]/50",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-medium text-white">
                    {item.name || item.rule_id}
                  </span>
                  <span
                    className={clsx(
                      "h-2 w-2 shrink-0 rounded-full",
                      item.enabled ? "bg-[#3d8b68]" : "bg-[#767676]",
                    )}
                  />
                </div>
                <div className="plt-mono mt-0.5 truncate text-[10px] text-[#767676]">
                  {item.rule_id} ·{" "}
                  {t("ui.modal.multi_streams_count", { count: item.stream_ids.length })}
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
          ) : !currentRule ? (
            <div className="flex h-full items-center justify-center text-[#767676]">
              {t("ui.modal.multi_empty")}
            </div>
          ) : (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1">
                  <label htmlFor="multi-rule-id" className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.multi_rule_id")}
                  </label>
                  <input
                    id="multi-rule-id"
                    value={currentRule.rule_id}
                    onChange={(e) =>
                      updateCurrent({ ...currentRule, rule_id: e.target.value.trim() })
                    }
                    className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="multi-rule-name" className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.multi_rule_name")}
                  </label>
                  <input
                    id="multi-rule-name"
                    value={currentRule.name}
                    onChange={(e) => updateCurrent({ ...currentRule, name: e.target.value })}
                    className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
                {currentRule.stream_ids.length < 2 && (
                  <div className="mt-1.5 flex items-start gap-2 rounded-[2px] border border-[var(--plt-warning)]/50 bg-[var(--plt-warning)]/10 p-2 text-[11px] text-[var(--plt-warning)] xl:hidden">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{t("ui.inspector.multi_need_two")}</span>
                  </div>
                )}
              </div>

              {/* 多选参与联合判定的摄像头 */}
              <div className="space-y-2 rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] p-3">
                <div className="font-medium text-white">{t("ui.modal.multi_streams_label")}</div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                  {streams.map((st) => {
                    const checked = currentRule.stream_ids.includes(st.stream_id);
                    return (
                      <label
                        key={st.stream_id}
                        className={clsx(
                          "flex cursor-pointer items-center gap-2 rounded-[2px] border px-2.5 py-1.5 transition-colors",
                          checked
                            ? "border-[#3d8b68] bg-[#2b5945]/25 text-white"
                            : "border-[#aaaaaa]/25 bg-[#1e2124] text-[#aaaaaa] hover:border-[#aaaaaa]/60",
                        )}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleStreamId(st.stream_id)}
                          className="h-3.5 w-3.5 accent-[#2b5945]"
                        />
                        <span className="truncate text-[11px]">
                          {st.name}{" "}
                          <span className="plt-mono text-[10px] text-[#767676]">
                            ({st.stream_id})
                          </span>
                        </span>
                      </label>
                    );
                  })}
                </div>
                {currentRule.stream_ids.length < 2 && (
                  <div className="mt-1.5 flex items-start gap-2 rounded-[2px] border border-[var(--plt-warning)]/50 bg-[var(--plt-warning)]/10 p-2 text-[11px] text-[var(--plt-warning)] xl:hidden">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{t("ui.inspector.multi_need_two")}</span>
                  </div>
                )}
              </div>

              <div className="space-y-1">
                <label htmlFor="multi-rule-type" className="block font-medium text-[#aaaaaa]">
                  {t("ui.modal.multi_rule_type")}
                </label>
                <select
                  id="multi-rule-type"
                  value={currentRule.rule}
                  onChange={(e) =>
                    updateCurrent({ ...currentRule, rule: e.target.value, params: {} })
                  }
                  className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-2 text-white outline-none focus:border-white"
                >
                  {multiRuleMetas.map((rm) => (
                    <option key={rm.name} value={rm.name}>
                      {rm.label} ({rm.name})
                    </option>
                  ))}
                </select>
                {currentRuleMeta?.description && (
                  <p className="text-[11px] text-[#767676]">{currentRuleMeta.description}</p>
                )}
              </div>

              <div className="rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619]/70 p-4">
                <div className="mb-3 text-xs font-semibold text-white">
                  {t("ui.modal.multi_params_title")}
                </div>
                <DynamicParamsForm
                  schema={currentRuleMeta?.params_schema}
                  value={currentRule.params}
                  onChange={(nextParams) => updateCurrent({ ...currentRule, params: nextParams })}
                  onValidationChange={setHasJsonError}
                />
              </div>

              <label className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2.5">
                <div>
                  <div className="font-medium text-white">{t("ui.modal.multi_enable_title")}</div>
                  <div className="text-[11px] text-[#767676]">
                    {t("ui.modal.multi_enable_desc")}
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={currentRule.enabled}
                  onChange={(e) => updateCurrent({ ...currentRule, enabled: e.target.checked })}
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
              {duplicateIndexSet.size > 0 ? (
                <span className="truncate text-[#ff4136]">
                  {t("ui.modal.multi_duplicate_warn")}
                </span>
              ) : (
                feedback && (
                  <span
                    className={clsx(
                      "truncate",
                      feedback.type === "ok" ? "text-[#3d8b68]" : "text-[#ff4136]",
                    )}
                  >
                    {feedback.text}
                  </span>
                )
              )}
            </div>

            <div className="flex shrink-0 items-center gap-2">
              {currentRule && (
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
                disabled={saving || duplicateIndexSet.size > 0 || hasJsonError || hasInvalidRule}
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
                {t("ui.modal.multi_save")}
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* 右侧实时检查器（占 34%）：参与联动摄像头拓扑与策略摘要 */}
      <aside className="hidden min-h-0 flex-col border-l border-[#aaaaaa]/20 bg-[#141619] xl:flex">
        <div className="border-b border-[#aaaaaa]/20 px-4 py-3">
          <div className="plt-mono flex items-center gap-2 text-[10px] tracking-[0.08em] text-[#3d8b68] uppercase">
            <Radio className="h-3 w-3" />
            {t("ui.inspector.header")}
          </div>
          <div className="mt-0.5 text-xs font-semibold text-white">
            {t("ui.inspector.multi_topology")}
          </div>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
          {currentRule && (
            <>
              <div className="space-y-2">
                <div className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                  {t("ui.inspector.multi_participants", {
                    count: currentRule.stream_ids.length,
                  })}
                </div>
                {currentRule.stream_ids.length < 2 && (
                  <div className="flex items-start gap-2 rounded-[2px] border border-[var(--plt-warning)]/50 bg-[var(--plt-warning)]/10 p-2.5 text-[11px] text-[var(--plt-warning)]">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{t("ui.inspector.multi_need_two")}</span>
                  </div>
                )}
                <div className="space-y-1.5">
                  {currentRule.stream_ids.map((sid) => {
                    const st = streams.find((item) => item.stream_id === sid);
                    return (
                      <button
                        key={sid}
                        type="button"
                        onClick={() => onJumpToCamera?.(sid)}
                        className="group flex w-full items-center justify-between gap-2 rounded-[2px] border border-[#aaaaaa]/20 bg-[#1e2124] px-3 py-2 text-left transition-colors hover:border-white/50"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <span
                              className={clsx(
                                "h-1.5 w-1.5 shrink-0 rounded-full",
                                st?.state === "RUNNING" ? "bg-[#3d8b68]" : "bg-[#767676]",
                              )}
                            />
                            <span className="truncate text-xs font-medium text-white">
                              {st?.name ?? sid}
                            </span>
                          </div>
                          <div className="plt-mono mt-0.5 truncate text-[10px] text-[#767676]">
                            {sid} · {st ? `${st.out_fps.toFixed(1)} FPS` : "OFFLINE"}
                          </div>
                        </div>
                        <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-[#767676] transition-colors group-hover:text-white" />
                      </button>
                    );
                  })}
                </div>
                {currentRule.stream_ids.length < 2 && (
                  <div className="mt-1.5 flex items-start gap-2 rounded-[2px] border border-[var(--plt-warning)]/50 bg-[var(--plt-warning)]/10 p-2 text-[11px] text-[var(--plt-warning)] xl:hidden">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{t("ui.inspector.multi_need_two")}</span>
                  </div>
                )}
              </div>

              <div className="space-y-2 rounded-[2px] border border-[#aaaaaa]/20 bg-[#1e2124] p-3">
                <div className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                  {t("ui.inspector.multi_summary")}
                </div>
                <div className="space-y-1.5 text-[11px]">
                  <div className="flex items-center justify-between">
                    <span className="text-[#767676]">{t("ui.modal.multi_rule_type")}</span>
                    <span className="plt-mono text-white">{currentRule.rule}</span>
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[#767676]">{t("ui.inspector.metric_state")}</span>
                    <span
                      className={clsx(
                        "plt-mono",
                        currentRule.enabled ? "text-[#3d8b68]" : "text-[#767676]",
                      )}
                    >
                      {currentRule.enabled ? "ENABLED" : "DISABLED"}
                    </span>
                  </div>
                </div>
                {currentRule.stream_ids.length < 2 && (
                  <div className="mt-1.5 flex items-start gap-2 rounded-[2px] border border-[var(--plt-warning)]/50 bg-[var(--plt-warning)]/10 p-2 text-[11px] text-[var(--plt-warning)] xl:hidden">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{t("ui.inspector.multi_need_two")}</span>
                  </div>
                )}
              </div>

              <div className="rounded-[2px] border border-[#2b5945]/50 bg-[#2b5945]/10 p-3 text-[11px] leading-relaxed text-[#9ad9bc]">
                {t("ui.inspector.multi_hot_reload")}
              </div>
            </>
          )}
        </div>
      </aside>

      <ConfirmDialog
        open={confirmDeleteOpen && currentRule !== null}
        title={t("ui.modal.delete")}
        message={t("ui.modal.confirm_delete_rule", {
          name: currentRule ? currentRule.name || currentRule.rule_id : "",
        })}
        variant="danger"
        onCancel={() => setConfirmDeleteOpen(false)}
        onConfirm={executeRemove}
      />
    </div>
  );
}
