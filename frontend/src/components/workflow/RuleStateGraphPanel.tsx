import clsx from "clsx";
import { ChevronDown, ChevronUp, GitBranch, Workflow } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useI18n } from "../../i18n";
import { useRuleStateStore } from "../../stores/useRuleStateStore";
import { useStreamStore } from "../../stores/useStreamStore";
import type { RuleMeta, RuleStateSnapshot, StateMachineSpec } from "../../types";
import { SegmentedTabs } from "../SegmentedTabs";
import { Tooltip } from "../Tooltip";
import { RuleStateSvgGraph } from "./RuleStateSvgGraph";

export interface RuleStateGraphPanelProps {
  /** 视频墙当前选中的焦点摄像头 ID */
  activeStreamId: string | null;
  className?: string;
}

interface ResolvedStateItem {
  snapshot: RuleStateSnapshot;
  spec: StateMachineSpec;
  ruleMeta: RuleMeta;
  ownerLabel: string;
}

/**
 * 总控大屏右侧上半区「后处理状态机」联动面板（方案 A）：
 * - 当全局没有任何带状态机的活跃规则时返回 null，完全不占用日志框高度；
 * - 跟随左侧视频墙焦点画面自动切换展示对应摄像头的完整 SVG 拓扑图；
 * - 若存在跨摄像头动作流状态机，自动提供「当前焦点 / 跨摄像头」双标签切换。
 */
export function RuleStateGraphPanel({ activeStreamId, className }: RuleStateGraphPanelProps) {
  const { t } = useI18n();
  const statesByKey = useRuleStateStore((s) => s.statesByKey);
  const meta = useRuleStateStore((s) => s.meta);
  const streams = useStreamStore((s) => s.streams);

  const [collapsed, setCollapsed] = useState(false);
  const [tab, setTab] = useState<"focus" | "multi">("focus");
  const [selectedRuleKey, setSelectedRuleKey] = useState<string | null>(null);
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);

  const { singleItems, multiItems } = useMemo(() => {
    if (!meta)
      return { singleItems: [] as ResolvedStateItem[], multiItems: [] as ResolvedStateItem[] };
    const singleMetaMap = new Map(meta.single_rules.map((r) => [r.name, r]));
    const multiMetaMap = new Map(meta.multi_rules.map((r) => [r.name, r]));
    const streamNameMap = new Map(streams.map((s) => [s.stream_id, s.name]));

    const singles: ResolvedStateItem[] = [];
    const multis: ResolvedStateItem[] = [];

    for (const snap of Object.values(statesByKey)) {
      if (snap.scope === "single") {
        const ruleMeta = singleMetaMap.get(snap.rule_name);
        if (ruleMeta?.state_machine) {
          singles.push({
            snapshot: snap,
            spec: ruleMeta.state_machine,
            ruleMeta,
            ownerLabel: streamNameMap.get(snap.owner_id) ?? snap.owner_id,
          });
        }
      } else {
        const ruleMeta = multiMetaMap.get(snap.rule_name);
        if (ruleMeta?.state_machine) {
          multis.push({
            snapshot: snap,
            spec: ruleMeta.state_machine,
            ruleMeta,
            ownerLabel: snap.owner_id,
          });
        }
      }
    }
    return { singleItems: singles, multiItems: multis };
  }, [meta, streams, statesByKey]);

  // 严格跟随当前焦点摄像头：若切到未绑定状态机的摄像头，不再回退显示其他摄像头的状态机
  const focusCandidates = useMemo(() => {
    if (!activeStreamId) return [];
    return singleItems.filter((item) => item.snapshot.owner_id === activeStreamId);
  }, [activeStreamId, singleItems]);

  const effectiveTab =
    tab === "multi" && multiItems.length > 0
      ? "multi"
      : focusCandidates.length > 0
        ? "focus"
        : multiItems.length > 0
          ? "multi"
          : "focus";

  const activeList = effectiveTab === "multi" ? multiItems : focusCandidates;
  const activeItem =
    activeList.find((item) => item.snapshot.state_key === selectedRuleKey) ?? activeList[0] ?? null;
  const activeStateKey = activeItem?.snapshot.state_key ?? null;

  useEffect(() => {
    if (!activeStateKey || collapsed) return;
    setNowSec(Date.now() / 1000);
    const timer = window.setInterval(() => {
      setNowSec(Date.now() / 1000);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [activeStateKey, collapsed]);

  if (!activeItem) {
    return null;
  }

  const { snapshot, spec, ruleMeta, ownerLabel } = activeItem;
  const elapsedSec = Math.max(0, nowSec - snapshot.entered_at);
  const statusBadge =
    snapshot.status === "fault"
      ? {
          label: t("ui.fsm.status_fault"),
          cls: "border-[#ff4136]/60 bg-[#ff4136]/15 text-[#ff857e]",
        }
      : snapshot.status === "completed"
        ? {
            label: t("ui.fsm.status_completed"),
            cls: "border-[#3d8b68] bg-[#2b5945]/25 text-[#9ad9bc]",
          }
        : {
            label: t("ui.fsm.status_active"),
            cls: "border-[#2b5945] bg-[#2b5945]/20 text-[#9ad9bc]",
          };

  return (
    <section
      className={clsx(
        "flex shrink-0 flex-col rounded-xs border border-[#aaaaaa]/25 bg-[#1e2124]",
        className,
      )}
    >
      {/* 顶部标题栏：名称 + 焦点/跨流切换 + 折叠开关 */}
      <div className="flex items-center justify-between gap-2 border-b border-[#aaaaaa]/20 px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <Workflow className="h-3.5 w-3.5 shrink-0 text-[#9ad9bc]" />
          <span className="truncate text-xs font-semibold text-white">
            {t("ui.fsm.panel_title")}
          </span>
          {!spec.is_linear && (
            <span className="inline-flex items-center gap-1 rounded-xs border border-[#d4a017]/40 bg-[#d4a017]/15 px-1.5 py-0.5 text-[10px] text-[#d4a017]">
              <GitBranch className="h-2.5 w-2.5" />
              DAG
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {focusCandidates.length > 0 && multiItems.length > 0 && (
            <SegmentedTabs
              value={effectiveTab}
              onChange={(next) => setTab(next as "focus" | "multi")}
              buttonClassName="px-1.5 py-0.5 text-[10px]"
              items={[
                {
                  id: "focus",
                  label:
                    focusCandidates.length > 1
                      ? `${t("ui.fsm.tab_focus")} · ${focusCandidates.length}`
                      : t("ui.fsm.tab_focus"),
                },
                {
                  id: "multi",
                  label:
                    multiItems.length > 1
                      ? `${t("ui.fsm.tab_multi")} · ${multiItems.length}`
                      : t("ui.fsm.tab_multi"),
                },
              ]}
            />
          )}

          <Tooltip label={collapsed ? t("ui.fsm.expand_panel") : t("ui.fsm.collapse_panel")}>
            <button
              type="button"
              aria-label={collapsed ? t("ui.fsm.expand_panel") : t("ui.fsm.collapse_panel")}
              onClick={() => setCollapsed((v) => !v)}
              className="inline-flex h-6 w-6 items-center justify-center rounded-[3px] text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              {collapsed ? (
                <ChevronDown className="h-3.5 w-3.5" />
              ) : (
                <ChevronUp className="h-3.5 w-3.5" />
              )}
            </button>
          </Tooltip>
        </div>
      </div>

      {!collapsed && (
        <div className="flex flex-col gap-2 p-3">
          {/* 规则元数据与运行态遥测摘要 */}
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <div className="flex min-w-0 items-center gap-1.5">
              <span className="plt-mono rounded-xs border border-[#aaaaaa]/25 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa]">
                {ownerLabel}
              </span>
              <span className="truncate font-medium text-white">{ruleMeta.label}</span>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <span
                className={clsx("rounded-xs border px-1.5 py-0.5 text-[10px]", statusBadge.cls)}
              >
                {statusBadge.label}
              </span>
              <span className="plt-mono rounded-xs border border-[#aaaaaa]/20 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa]">
                {elapsedSec.toFixed(1)}s
              </span>
              <span className="plt-mono rounded-xs border border-[#aaaaaa]/20 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa]">
                {t("ui.fsm.cycle_label", { count: snapshot.cycle_count })}
              </span>
            </div>
          </div>

          {/* 同一摄像头/跨流存在多条状态机规则时提供切换胶囊 */}
          {activeList.length > 1 && (
            <div className="flex flex-wrap items-center gap-1">
              {activeList.map((item) => {
                const selected = item.snapshot.state_key === activeItem.snapshot.state_key;
                const duplicateRuleCount = activeList.filter(
                  (other) =>
                    other.snapshot.owner_id === item.snapshot.owner_id &&
                    other.snapshot.rule_name === item.snapshot.rule_name,
                ).length;
                const indexSuffix =
                  duplicateRuleCount > 1 ? ` #${(item.snapshot.binding_index ?? 0) + 1}` : "";
                return (
                  <button
                    key={item.snapshot.state_key}
                    type="button"
                    onClick={() => setSelectedRuleKey(item.snapshot.state_key)}
                    className={clsx(
                      "inline-flex items-center gap-1.5 rounded-xs border px-2 py-0.5 text-[10px] transition-colors",
                      selected
                        ? "border-white bg-white/10 font-medium text-white"
                        : "border-[#aaaaaa]/20 bg-[#141619] text-[#aaaaaa] hover:text-white",
                    )}
                  >
                    <span
                      className={clsx(
                        "h-1.5 w-1.5 shrink-0 rounded-full",
                        item.snapshot.status === "fault"
                          ? "bg-[#ff4136]"
                          : item.snapshot.status === "completed"
                            ? "bg-[#3d8b68]"
                            : "bg-[#2b95d6]",
                      )}
                    />
                    <span>
                      {item.ownerLabel} · {item.ruleMeta.label}
                      {indexSuffix}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {/* 完整 SVG 状态机拓扑图 */}
          <div className="rounded-xs border border-[#aaaaaa]/20 bg-[#141619] p-2">
            <RuleStateSvgGraph spec={spec} snapshot={snapshot} />
          </div>
        </div>
      )}
    </section>
  );
}
