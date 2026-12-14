import clsx from "clsx";
import { AlertTriangle, GitMerge, Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { useI18n } from "../i18n";
import { fetchMultiStreamRules, saveMultiStreamRules } from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { MultiStreamRuleConfig, RuleMeta } from "../types";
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
import { Tooltip } from "./Tooltip";

export interface MultiRulesEditorProps {
  multiRuleMetas: RuleMeta[];
  onJumpToCamera?: (streamId: string) => void;
  onDirtyChange?: (dirty: boolean) => void;
}

const INPUT_CLS =
  "w-full rounded-sm border border-(--plt-hairline-strong) bg-(--plt-floor) px-3 py-1.5 text-white outline-none focus:border-white";

const comboKeyOf = (r: Pick<MultiStreamRuleConfig, "rule" | "stream_ids">) =>
  `${r.rule}::${[...new Set(r.stream_ids)].sort().join(",")}`;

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
        const items = await fetchMultiStreamRules(apiBaseUrl);
        if (cancelled) return;
        setRules(items);
        setSelectedIdx(0);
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
  }, [apiBaseUrl]);

  const currentRule = rules[selectedIdx] ?? null;
  const currentRuleMeta = currentRule
    ? multiRuleMetas.find((m) => m.name === currentRule.rule)
    : undefined;

  const updateCurrent = (next: MultiStreamRuleConfig) => {
    setRules((prev) => prev.map((r, i) => (i === selectedIdx ? next : r)));
    setDirty(true);
  };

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
        } else idMap.set(rid, idx);
      }
      if (r.stream_ids.length >= 2) {
        const key = comboKeyOf(r);
        const prevCombo = comboMap.get(key);
        if (prevCombo !== undefined) {
          dupes.add(prevCombo);
          dupes.add(idx);
        } else comboMap.set(key, idx);
      }
    });
    return dupes;
  })();

  // 自动寻找尚未被占用的 (规则类型 + 2路摄像头) 组合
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
      if (allIds.length > 2 && !usedCombos.has(comboKeyOf({ rule: rm.name, stream_ids: allIds }))) {
        return { rule: rm.name, stream_ids: allIds };
      }
    }
    return null;
  })();

  const handleAdd = () => {
    if (!nextAvailablePreset) return;
    let seq = rules.length + 1;
    const existingIds = new Set(rules.map((r) => r.rule_id));
    while (existingIds.has(`co_alert_${String(seq).padStart(2, "0")}`)) seq += 1;
    setRules((prev) => [
      ...prev,
      {
        rule_id: `co_alert_${String(seq).padStart(2, "0")}`,
        name: t("ui.modal.multi_default_name", { index: seq }),
        rule: nextAvailablePreset.rule,
        stream_ids: nextAvailablePreset.stream_ids,
        enabled: true,
        params: {},
      },
    ]);
    setSelectedIdx(rules.length);
    setDirty(true);
    setFeedback(null);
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
    updateCurrent({
      ...currentRule,
      stream_ids: exists
        ? currentRule.stream_ids.filter((id) => id !== sid)
        : [...currentRule.stream_ids, sid],
    });
  };

  const hasInvalidRule = rules.some((r) => !r.rule_id.trim() || r.stream_ids.length < 2);

  const handleSave = async () => {
    setFeedback(null);
    for (const r of rules) {
      if (!r.rule_id.trim()) return setFeedback({ type: "err", text: t("ui.modal.multi_rule_id") });
      if (r.stream_ids.length < 2) {
        return setFeedback({ type: "err", text: t("ui.inspector.multi_need_two") });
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
      setFeedback({ type: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setSaving(false);
    }
  };

  const needTwoWarning = currentRule && currentRule.stream_ids.length < 2 && (
    <div className="flex items-start gap-2 rounded-xs border border-(--plt-warning)/50 bg-(--plt-warning)/10 p-2 text-[11px] text-(--plt-warning)">
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span>{t("ui.inspector.multi_need_two")}</span>
    </div>
  );

  return (
    <>
      <ConfigSplitLayout
        header={
          <ConfigHeader
            step="/03"
            icon={<GitMerge className="h-4 w-4" />}
            title={t("ui.nav.rules")}
            tag={t("ui.nav.rules_tag")}
            subtitle={t("ui.nav.rules_desc")}
            dirty={dirty}
          />
        }
        footer={
          <ConfigFooter
            feedback={feedback}
            feedbackNode={
              duplicateIndexSet.size > 0 ? (
                <span className="truncate text-(--plt-error)">
                  {t("ui.modal.multi_duplicate_warn")}
                </span>
              ) : undefined
            }
            dirty={dirty}
            saving={saving}
            onDelete={currentRule ? () => setConfirmDeleteOpen(true) : undefined}
            onSave={() => void handleSave()}
            saveLabel={t("ui.modal.multi_save")}
            saveDisabled={duplicateIndexSet.size > 0 || hasJsonError || hasInvalidRule}
          />
        }
        sidebar={
          <ConfigSidebar
            action={
              <Tooltip
                label={
                  nextAvailablePreset ? t("ui.modal.multi_add") : t("ui.modal.multi_all_added")
                }
                align="left"
              >
                <button
                  type="button"
                  disabled={!nextAvailablePreset}
                  onClick={handleAdd}
                  className="mb-3 inline-flex w-full items-center justify-center gap-1.5 rounded-sm border border-dashed border-(--plt-hairline-strong) bg-transparent px-3 py-2 text-xs font-semibold text-white transition-colors hover:border-white hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Plus className="h-3.5 w-3.5" />
                  {t("ui.modal.multi_add")}
                </button>
              </Tooltip>
            }
          >
            {rules.map((item, idx) => (
              <ConfigListItem
                key={idx}
                active={idx === selectedIdx}
                danger={duplicateIndexSet.has(idx)}
                title={item.name || item.rule_id}
                enabled={item.enabled}
                subtitle={`${item.rule_id} · ${t("ui.modal.multi_streams_count", { count: item.stream_ids.length })}`}
                onClick={() => setSelectedIdx(idx)}
              />
            ))}
          </ConfigSidebar>
        }
        inspector={
          <ConfigInspector
            title={t("ui.inspector.multi_topology")}
            notice={currentRule ? t("ui.inspector.multi_hot_reload") : undefined}
          >
            {currentRule && (
              <>
                <div className="space-y-2">
                  <div className="plt-mono text-[10px] tracking-[0.06em] text-(--plt-graphite) uppercase">
                    {t("ui.inspector.multi_participants", { count: currentRule.stream_ids.length })}
                  </div>
                  {needTwoWarning}
                  <div className="space-y-1.5">
                    {currentRule.stream_ids.map((sid) => {
                      const st = streams.find((item) => item.stream_id === sid);
                      return (
                        <InspectorCameraLink
                          key={sid}
                          name={st?.name ?? sid}
                          meta={`${sid} · ${st ? `${st.out_fps.toFixed(1)} FPS` : "OFFLINE"}`}
                          running={st?.state === "RUNNING"}
                          onClick={() => onJumpToCamera?.(sid)}
                        />
                      );
                    })}
                  </div>
                </div>

                <div className="space-y-2 rounded-xs border border-(--plt-hairline) bg-(--plt-surface) p-3">
                  <div className="plt-mono text-[10px] tracking-[0.06em] text-(--plt-graphite) uppercase">
                    {t("ui.inspector.multi_summary")}
                  </div>
                  <div className="space-y-1.5 text-[11px]">
                    <div className="flex items-center justify-between">
                      <span className="text-(--plt-graphite)">{t("ui.modal.multi_rule_type")}</span>
                      <span className="plt-mono text-white">{currentRule.rule}</span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span className="text-(--plt-graphite)">
                        {t("ui.inspector.metric_state")}
                      </span>
                      <span
                        className={clsx(
                          "plt-mono",
                          currentRule.enabled
                            ? "text-(--plt-accent-bright)"
                            : "text-(--plt-graphite)",
                        )}
                      >
                        {currentRule.enabled ? "ENABLED" : "DISABLED"}
                      </span>
                    </div>
                  </div>
                </div>
              </>
            )}
          </ConfigInspector>
        }
      >
        <ConfigCenterState
          loading={loading}
          empty={!currentRule}
          emptyText={t("ui.modal.multi_empty")}
        >
          {currentRule && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <ConfigField htmlFor="multi-rule-id" label={t("ui.modal.multi_rule_id")}>
                  <input
                    id="multi-rule-id"
                    value={currentRule.rule_id}
                    onChange={(e) =>
                      updateCurrent({ ...currentRule, rule_id: e.target.value.trim() })
                    }
                    className={clsx("plt-mono", INPUT_CLS)}
                  />
                </ConfigField>
                <ConfigField htmlFor="multi-rule-name" label={t("ui.modal.multi_rule_name")}>
                  <input
                    id="multi-rule-name"
                    value={currentRule.name}
                    onChange={(e) => updateCurrent({ ...currentRule, name: e.target.value })}
                    className={INPUT_CLS}
                  />
                </ConfigField>
              </div>

              <div className="space-y-2 rounded-xs border border-(--plt-hairline) bg-(--plt-floor) p-3">
                <div className="font-medium text-white">{t("ui.modal.multi_streams_label")}</div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                  {streams.map((st) => {
                    const checked = currentRule.stream_ids.includes(st.stream_id);
                    return (
                      <label
                        key={st.stream_id}
                        className={clsx(
                          "flex cursor-pointer items-center gap-2 rounded-xs border px-2.5 py-1.5 transition-colors",
                          checked
                            ? "border-(--plt-accent-bright) bg-(--plt-accent)/25 text-white"
                            : "border-(--plt-hairline) bg-(--plt-surface) text-(--plt-silver) hover:border-(--plt-hairline-strong)",
                        )}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleStreamId(st.stream_id)}
                          className="h-3.5 w-3.5 accent-(--plt-accent)"
                        />
                        <span className="truncate text-[11px]">
                          {st.name}{" "}
                          <span className="plt-mono text-[10px] text-(--plt-graphite)">
                            ({st.stream_id})
                          </span>
                        </span>
                      </label>
                    );
                  })}
                </div>
                <div className="xl:hidden">{needTwoWarning}</div>
              </div>

              <ConfigField
                htmlFor="multi-rule-type"
                label={t("ui.modal.multi_rule_type")}
                hint={currentRuleMeta?.description}
              >
                <select
                  id="multi-rule-type"
                  value={currentRule.rule}
                  onChange={(e) =>
                    updateCurrent({ ...currentRule, rule: e.target.value, params: {} })
                  }
                  className="w-full rounded-sm border border-(--plt-hairline-strong) bg-(--plt-floor) px-3 py-2 text-white outline-none focus:border-white"
                >
                  {multiRuleMetas.map((rm) => (
                    <option key={rm.name} value={rm.name}>
                      {rm.label} ({rm.name})
                    </option>
                  ))}
                </select>
              </ConfigField>

              <ConfigParamsCard title={t("ui.modal.multi_params_title")}>
                <DynamicParamsForm
                  schema={currentRuleMeta?.params_schema}
                  value={currentRule.params}
                  onChange={(nextParams) => updateCurrent({ ...currentRule, params: nextParams })}
                  onValidationChange={setHasJsonError}
                />
              </ConfigParamsCard>

              <ConfigToggleCard
                title={t("ui.modal.multi_enable_title")}
                description={t("ui.modal.multi_enable_desc")}
                checked={currentRule.enabled}
                onChange={(checked) => updateCurrent({ ...currentRule, enabled: checked })}
              />
            </div>
          )}
        </ConfigCenterState>
      </ConfigSplitLayout>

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
    </>
  );
}
