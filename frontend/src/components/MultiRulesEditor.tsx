import { useEffect, useState } from "react";
import { ArrowUpRight, Loader2, Plus, Save, SlidersHorizontal, Trash2, X } from "lucide-react";
import clsx from "clsx";
import { useI18n } from "../i18n";
import { fetchMultiStreamRules, saveMultiStreamRules } from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { MultiStreamRuleConfig, RuleMeta } from "../types";
import { DynamicParamsForm } from "./DynamicParamsForm";

export interface MultiRulesEditorProps {
  multiRuleMetas: RuleMeta[];
  onJumpToCamera?: (streamId: string) => void;
}

/**
 * 跨摄像头联动规则（方案 2：全宽战术总览表 + 右侧 640px 滑出编辑抽屉）：
 * 主视图满屏展示所有多摄像头联合规则及参与点位在线态；
 * 点击任意行或「新增」在右侧滑出固定 640px 抽屉编辑参数，保存后零断流热重载。
 */
export function MultiRulesEditor({ multiRuleMetas, onJumpToCamera }: MultiRulesEditorProps) {
  const { t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);

  const [rules, setRules] = useState<MultiStreamRuleConfig[]>([]);
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [feedback, setFeedback] = useState<{ type: "ok" | "err"; text: string } | null>(null);

  useEffect(() => {
    setLoading(true);
    setFeedback(null);
    void (async () => {
      try {
        const items = await fetchMultiStreamRules(apiBaseUrl);
        setRules(items);
        setSelectedIdx(null);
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

  useEffect(() => {
    if (selectedIdx === null) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSelectedIdx(null);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [selectedIdx]);

  const currentRule = selectedIdx !== null ? (rules[selectedIdx] ?? null) : null;
  const currentRuleMeta = currentRule
    ? multiRuleMetas.find((m) => m.name === currentRule.rule)
    : undefined;

  const updateCurrent = (next: MultiStreamRuleConfig) => {
    if (selectedIdx === null) return;
    setRules((prev) => prev.map((r, i) => (i === selectedIdx ? next : r)));
    setDirty(true);
  };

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
    if (selectedIdx === null || !currentRule) return;
    const next = rules.filter((_, i) => i !== selectedIdx);
    setRules(next);
    setSelectedIdx(null);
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
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden bg-[#141619]">
      {/* 工具栏 */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#aaaaaa]/20 bg-[#141619] px-6 py-2.5">
        <div className="flex items-center gap-3 text-xs">
          {dirty && (
            <span className="plt-mono rounded-[2px] border border-[#d4a017]/60 bg-[#d4a017]/15 px-2 py-0.5 text-[11px] text-[#f5d061]">
              {t("ui.table.unsaved_banner")}
            </span>
          )}
          {feedback && (
            <span
              className={clsx(
                "text-xs",
                feedback.type === "ok" ? "text-[#3d8b68]" : "text-[#ff4136]",
              )}
            >
              {feedback.text}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          {dirty && (
            <button
              type="button"
              disabled={saving}
              onClick={() => void handleSave()}
              className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#3d8b68] bg-[#2b5945] px-3 py-1.5 text-xs font-semibold text-white hover:bg-[#356d55] disabled:opacity-50"
            >
              {saving ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              {t("ui.modal.multi_save")}
            </button>
          )}
          <button
            type="button"
            onClick={handleAdd}
            className="inline-flex items-center gap-1.5 rounded-[4px] bg-white px-3 py-1.5 text-xs font-semibold text-[#1e2124] hover:bg-[#e6e6e6]"
          >
            <Plus className="h-3.5 w-3.5" />
            {t("ui.modal.multi_add")}
          </button>
        </div>
      </div>

      {/* 全宽战术总览表 */}
      <div className="flex-1 overflow-auto">
        {loading ? (
          <div className="flex h-full items-center justify-center text-xs text-[#aaaaaa]">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            {t("ui.modal.loading_config")}
          </div>
        ) : rules.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-[#767676]">
            {t("ui.modal.multi_empty")}
          </div>
        ) : (
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 z-10 border-b border-[#aaaaaa]/25 bg-[#1e2124]">
              <tr className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                <th className="px-6 py-2.5 font-medium">{t("ui.table.col_id")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_name")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_engine")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_participants")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_status")}</th>
                <th className="px-6 py-2.5 text-right font-medium">{t("ui.table.col_action")}</th>
              </tr>
            </thead>
            <tbody>
              {rules.map((item, idx) => {
                const active = idx === selectedIdx;
                return (
                  <tr
                    key={`${item.rule_id}-${idx}`}
                    onClick={() => setSelectedIdx(idx)}
                    className={clsx(
                      "cursor-pointer border-b border-[#aaaaaa]/15 transition-colors",
                      active ? "bg-[#1e2124]" : "hover:bg-[#1e2124]/70",
                    )}
                  >
                    <td className="plt-mono px-6 py-3 font-medium text-white">
                      <span
                        className={clsx(
                          "inline-block border-l-2 pl-2.5",
                          active ? "border-[#3d8b68]" : "border-transparent",
                        )}
                      >
                        {item.rule_id}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-medium text-white">{item.name || "--"}</td>
                    <td className="plt-mono px-4 py-3 text-[#aaaaaa]">{item.rule}</td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {item.stream_ids.map((sid) => {
                          const st = streams.find((s) => s.stream_id === sid);
                          return (
                            <button
                              key={sid}
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                onJumpToCamera?.(sid);
                              }}
                              className="plt-mono inline-flex items-center gap-1 rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa] hover:border-white hover:text-white"
                            >
                              <span
                                className={clsx(
                                  "h-1.5 w-1.5 rounded-full",
                                  st?.state === "RUNNING" ? "bg-[#3d8b68]" : "bg-[#767676]",
                                )}
                              />
                              {sid}
                              <ArrowUpRight className="h-2.5 w-2.5" />
                            </button>
                          );
                        })}
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <span className="plt-mono inline-flex items-center gap-1.5 text-[11px]">
                        <span
                          className={clsx(
                            "h-2 w-2 rounded-full",
                            item.enabled ? "bg-[#3d8b68]" : "bg-[#767676]",
                          )}
                        />
                        <span className={item.enabled ? "text-[#9ad9bc]" : "text-[#767676]"}>
                          {item.enabled ? "ENABLED" : "DISABLED"}
                        </span>
                      </span>
                    </td>
                    <td className="px-6 py-3 text-right">
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          setSelectedIdx(idx);
                        }}
                        className="inline-flex items-center gap-1 rounded-[3px] border border-[#aaaaaa]/30 px-2.5 py-1 text-[11px] text-[#aaaaaa] hover:border-white hover:text-white"
                      >
                        <SlidersHorizontal className="h-3 w-3" />
                        {t("ui.table.edit")}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* 右侧 640px 滑出编辑抽屉 */}
      {currentRule && (
        <>
          <div
            onClick={() => setSelectedIdx(null)}
            className="absolute inset-0 z-20 bg-black/45"
          />
          <aside className="absolute inset-y-0 right-0 z-30 flex w-full max-w-[640px] flex-col border-l border-[#aaaaaa]/35 bg-[#1e2124] shadow-[-12px_0_32px_rgba(0,0,0,0.65)]">
            <div className="flex items-center justify-between gap-3 border-b border-[#aaaaaa]/25 bg-[#141619] px-5 py-3.5">
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold text-white">
                  {currentRule.name || currentRule.rule_id}
                </div>
                <div className="plt-mono mt-0.5 text-[11px] text-[#767676]">
                  {currentRule.rule_id} · {currentRule.rule}
                </div>
              </div>
              <button
                type="button"
                aria-label={t("ui.table.drawer_close")}
                onClick={() => setSelectedIdx(null)}
                className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 space-y-4 overflow-y-auto p-5 text-xs">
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

              <div className="space-y-2 rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] p-3">
                <div className="font-medium text-white">{t("ui.modal.multi_streams_label")}</div>
                <div className="grid grid-cols-2 gap-2">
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

            <div className="flex items-center justify-between gap-3 border-t border-[#aaaaaa]/25 bg-[#141619] px-5 py-3">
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
                <button
                  type="button"
                  disabled={saving}
                  onClick={handleRemove}
                  className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#ff4136]/50 bg-[#ff4136]/10 px-3 py-1.5 text-xs font-medium text-[#ff4136] hover:bg-[#ff4136]/20 disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  {t("ui.modal.delete")}
                </button>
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
          </aside>
        </>
      )}
    </div>
  );
}
