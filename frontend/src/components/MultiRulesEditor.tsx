import { useEffect, useState } from "react";
import { Loader2, Plus, Save, Trash2 } from "lucide-react";
import clsx from "clsx";
import { useI18n } from "../i18n";
import { fetchMultiStreamRules, saveMultiStreamRules } from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { MultiStreamRuleConfig, RuleMeta } from "../types";
import { DynamicParamsForm } from "./DynamicParamsForm";

export interface MultiRulesEditorProps {
  multiRuleMetas: RuleMeta[];
}

/**
 * 跨摄像头联动规则可视化配置面板（Palantir Gotham 暗色战术风）：
 * 支持新增/编辑/删除多摄像头联合规则、勾选参与摄像头、Schema 驱动参数表单及 SQLite 实时热重载（不中断视频流）。
 */
export function MultiRulesEditor({ multiRuleMetas }: MultiRulesEditorProps) {
  const { t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);

  const [rules, setRules] = useState<MultiStreamRuleConfig[]>([]);
  const [selectedIdx, setSelectedIdx] = useState<number>(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [feedback, setFeedback] = useState<{ type: "ok" | "err"; text: string } | null>(null);

  // 1) 挂载时从后端加载当前 SQLite 持久化的全部跨摄像头联动规则
  useEffect(() => {
    setLoading(true);
    setFeedback(null);
    void (async () => {
      try {
        const items = await fetchMultiStreamRules(apiBaseUrl);
        setRules(items);
        setSelectedIdx(0);
        setDirty(false);
      } catch (err) {
        setFeedback({
          type: "err",
          text: err instanceof Error ? err.message : String(err),
        });
      } finally {
        setLoading(false);
      }
    })();
  }, [apiBaseUrl]);

  const currentRule = rules[selectedIdx] ?? null;
  const currentRuleMeta = currentRule
    ? multiRuleMetas.find((m) => m.name === currentRule.rule)
    : undefined;

  const updateCurrent = (next: MultiStreamRuleConfig) => {
    setRules((prev) => prev.map((r, i) => (i === selectedIdx ? next : r)));
    setDirty(true);
  };

  // 2) 在左侧列表追加一条新的跨摄像头联动规则并默认勾选前两路摄像头
  const handleAdd = () => {
    const nextIdx = rules.length + 1;
    const defaultRuleName = multiRuleMetas[0]?.name ?? "multi_cam_co_alert";
    const defaultStreams = streams.slice(0, 2).map((s) => s.stream_id);
    const created: MultiStreamRuleConfig = {
      rule_id: `co_alert_${String(nextIdx).padStart(2, "0")}`,
      name: t("ui.modal.multi_default_name", { index: nextIdx }),
      rule: defaultRuleName,
      stream_ids: defaultStreams,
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

  // 3) 保存全量跨摄像头规则至 SQLite 并热重载全局 RuleCoordinator（零视频中断）
  const handleSave = async () => {
    setSaving(true);
    setFeedback(null);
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
    <div className="flex min-h-0 flex-1 overflow-hidden">
      {/* 左侧跨摄像头联动规则列表 */}
      <aside className="flex w-72 shrink-0 flex-col border-r border-[#aaaaaa]/20 bg-[#141619] p-3">
        <button
          type="button"
          onClick={handleAdd}
          className="mb-3 inline-flex w-full items-center justify-center gap-1.5 rounded-[4px] border border-dashed border-[#aaaaaa]/45 bg-transparent px-3 py-2 text-xs font-semibold text-white transition-colors hover:border-white hover:bg-white/5"
        >
          <Plus className="h-3.5 w-3.5" />
          {t("ui.modal.multi_add")}
        </button>

        <div className="flex-1 space-y-1.5 overflow-y-auto">
          {rules.map((item, idx) => {
            const active = idx === selectedIdx;
            return (
              <button
                key={`${item.rule_id}-${idx}`}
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

      {/* 右侧表单与底部保存条 */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <div className="flex-1 overflow-y-auto px-7 py-6 text-xs">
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
            <div className="max-w-3xl space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1">
                  <label className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.multi_rule_id")}
                  </label>
                  <input
                    value={currentRule.rule_id}
                    onChange={(e) =>
                      updateCurrent({ ...currentRule, rule_id: e.target.value.trim() })
                    }
                    className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
                <div className="space-y-1">
                  <label className="block font-medium text-[#aaaaaa]">
                    {t("ui.modal.multi_rule_name")}
                  </label>
                  <input
                    value={currentRule.name}
                    onChange={(e) => updateCurrent({ ...currentRule, name: e.target.value })}
                    className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                  />
                </div>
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
              </div>

              <div className="space-y-1">
                <label className="block font-medium text-[#aaaaaa]">
                  {t("ui.modal.multi_rule_type")}
                </label>
                <select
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
                />
              </div>

              <label className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2.5">
                <div>
                  <div className="font-medium text-white">{t("ui.modal.multi_enable_title")}</div>
                  <div className="text-[11px] text-[#767676]">{t("ui.modal.multi_enable_desc")}</div>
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
        <div className="flex items-center justify-between gap-3 border-t border-[#aaaaaa]/20 bg-[#141619] px-7 py-3">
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
              disabled={saving}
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
  );
}
