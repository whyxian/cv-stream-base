import clsx from "clsx";
import { Check, GitBranch, Maximize2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useI18n } from "../../i18n";
import { useRuleStateStore } from "../../stores/useRuleStateStore";
import type { RuleStateSnapshot, StateMachineSpec } from "../../types";
import { Tooltip } from "../Tooltip";

export interface RuleStateCompactBarProps {
  streamId: string | null;
  /** 点击展开按钮时的回调（例如在工位卡片中展开完整图，或在大屏中聚焦该流） */
  onExpand?: (snapshot: RuleStateSnapshot) => void;
}

/**
 * 嵌在 StreamPlayer 底部的 28px 极简战术进度条：
 * - 仅在当前流绑定了带 state_machine 的活跃规则时渲染；
 * - 多规则绑定时左侧自动显示 1/N 切换胶囊；
 * - 内置 1 秒局部计时器实时刷新当前步骤停留时长，不触发外层视频重渲染。
 */
export function RuleStateCompactBar({ streamId, onExpand }: RuleStateCompactBarProps) {
  const { t } = useI18n();
  const statesByKey = useRuleStateStore((s) => s.statesByKey);
  const meta = useRuleStateStore((s) => s.meta);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);

  // 1) 筛选当前摄像头下的单流状态机及该摄像头参与的跨摄像头状态机（先单流后跨流）
  const items = useMemo(() => {
    if (!streamId || !meta) return [];
    const singleMap = new Map<string, { spec: StateMachineSpec; label: string }>();
    for (const rule of meta.single_rules) {
      if (rule.state_machine) {
        singleMap.set(rule.name, { spec: rule.state_machine, label: rule.label });
      }
    }
    const multiMap = new Map<string, { spec: StateMachineSpec; label: string }>();
    for (const rule of meta.multi_rules) {
      if (rule.state_machine) {
        multiMap.set(rule.name, { spec: rule.state_machine, label: rule.label });
      }
    }
    const singles: Array<{ snapshot: RuleStateSnapshot; spec: StateMachineSpec; label: string }> =
      [];
    const multis: Array<{ snapshot: RuleStateSnapshot; spec: StateMachineSpec; label: string }> =
      [];
    for (const snap of Object.values(statesByKey)) {
      if (snap.scope === "single" && snap.owner_id === streamId) {
        const entry = singleMap.get(snap.rule_name);
        if (entry) {
          singles.push({ snapshot: snap, spec: entry.spec, label: entry.label });
        }
      } else if (snap.scope === "multi" && snap.stream_ids.includes(streamId)) {
        const entry = multiMap.get(snap.rule_name);
        if (entry) {
          multis.push({ snapshot: snap, spec: entry.spec, label: entry.label });
        }
      }
    }
    return [...singles, ...multis];
  }, [streamId, meta, statesByKey]);

  const activeItem = items.length > 0 ? items[selectedIdx % items.length] : null;
  const activeStateKey = activeItem?.snapshot.state_key ?? null;

  // 2) 仅在存在活跃状态机时启动 1 秒计时器更新当前步骤停留时长
  useEffect(() => {
    if (!activeStateKey) return;
    setNowSec(Date.now() / 1000);
    const timer = window.setInterval(() => {
      setNowSec(Date.now() / 1000);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [activeStateKey]);

  if (!activeItem) {
    return null;
  }

  const { snapshot, spec } = activeItem;
  const visitedSet = new Set(snapshot.visited_states);
  const elapsedSec = Math.max(0, nowSec - snapshot.entered_at);
  const currentNode = spec.nodes.find((n) => n.id === snapshot.current_state);

  return (
    <div
      className="@container flex h-7 shrink-0 items-center justify-between gap-2 border-t border-[#aaaaaa]/20 bg-[#141619] px-2 text-[11px]"
      onClick={(e) => e.stopPropagation()}
      onDoubleClick={(e) => e.stopPropagation()}
    >
      <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden">
        {/* 多规则切换胶囊（单流 + 参与的跨流状态机统一轮换） */}
        {items.length > 1 && (
          <Tooltip label={`${activeItem.label} · ${t("ui.fsm.switch_rule")}`}>
            <button
              type="button"
              onClick={() => setSelectedIdx((prev) => (prev + 1) % items.length)}
              className="plt-mono shrink-0 rounded-xs border border-[#aaaaaa]/30 bg-[#1e2124] px-1 py-0.5 text-[10px] text-[#aaaaaa] hover:border-white hover:text-white"
            >
              {(selectedIdx % items.length) + 1}/{items.length}
            </button>
          </Tooltip>
        )}

        {/* 跨摄像头联合状态机标识 */}
        {snapshot.scope === "multi" && (
          <Tooltip label={activeItem.label}>
            <span className="shrink-0 rounded-xs border border-[#2b95d6]/50 bg-[#2b95d6]/15 px-1 py-0.5 text-[9px] leading-none font-medium text-[#7cc4f0]">
              {t("ui.fsm.multi_badge")}
            </span>
          </Tooltip>
        )}

        {/* 非线性分支标记 */}
        {!spec.is_linear && (
          <Tooltip label={t("ui.fsm.branch_badge")}>
            <span className="inline-flex shrink-0 items-center text-[#d4a017]">
              <GitBranch className="h-3 w-3" />
            </span>
          </Tooltip>
        )}

        {/* 常规宽度：完整紧凑胶囊链 */}
        <div className="hidden min-w-0 flex-1 items-center gap-1 overflow-hidden @sm:flex">
          {spec.nodes.map((node, idx) => {
            const isCurrent = node.id === snapshot.current_state;
            const isFault = isCurrent && snapshot.status === "fault";
            const isVisited = !isCurrent && visitedSet.has(node.id);

            return (
              <div key={node.id} className="flex min-w-0 items-center gap-1">
                {idx > 0 && (
                  <span
                    className={clsx(
                      "h-px w-2 shrink-0",
                      isVisited || isCurrent ? "bg-[#3d8b68]" : "bg-[#aaaaaa]/25",
                    )}
                  />
                )}
                <span
                  className={clsx(
                    "inline-flex shrink-0 items-center gap-1 rounded-xs border px-1.5 py-0.5 text-[10px] leading-none transition-colors",
                    isFault
                      ? "border-[#ff4136] bg-[#ff4136]/20 text-[#ff857e]"
                      : isCurrent
                        ? "border-white bg-[#1e2124] font-semibold text-white"
                        : isVisited
                          ? "border-[#2b5945] bg-[#2b5945]/25 text-[#9ad9bc]"
                          : "border-[#aaaaaa]/20 text-[#767676]",
                  )}
                >
                  {isVisited && <Check className="h-2.5 w-2.5 text-[#3d8b68]" />}
                  {isCurrent && (
                    <span
                      className={clsx(
                        "h-1.5 w-1.5 rounded-full",
                        isFault ? "bg-[#ff4136]" : "animate-pulse bg-[#3d8b68]",
                      )}
                    />
                  )}
                  <span className="plt-mono">{node.id}</span>
                  <span className="hidden truncate @md:inline">{node.label}</span>
                </span>
              </div>
            );
          })}
        </div>

        {/* 极窄容器降级态（如 3x3 九宫格）：点阵进度 + 当前步名称 */}
        <div className="flex min-w-0 flex-1 items-center gap-1.5 @sm:hidden">
          <div className="flex shrink-0 items-center gap-0.5">
            {spec.nodes.map((node) => {
              const isCurrent = node.id === snapshot.current_state;
              const isVisited = !isCurrent && visitedSet.has(node.id);
              return (
                <span
                  key={node.id}
                  className={clsx(
                    "h-1.5 w-1.5 rounded-full",
                    isCurrent && snapshot.status === "fault"
                      ? "bg-[#ff4136]"
                      : isCurrent
                        ? "bg-white"
                        : isVisited
                          ? "bg-[#3d8b68]"
                          : "bg-[#aaaaaa]/25",
                  )}
                />
              );
            })}
          </div>
          <span className="truncate text-[10px] font-medium text-white">
            <span className="plt-mono mr-1 text-[#9ad9bc]">{snapshot.current_state}</span>
            {currentNode?.label ?? ""}
          </span>
        </div>
      </div>

      {/* 右侧：停留时长 + 周期计数 + 展开拓扑按钮 */}
      <div className="flex shrink-0 items-center gap-1.5">
        <span
          className={clsx(
            "plt-mono text-[10px]",
            snapshot.status === "fault" ? "text-[#ff857e]" : "text-[#aaaaaa]",
          )}
        >
          {elapsedSec.toFixed(0)}s
        </span>
        {snapshot.cycle_count > 0 && (
          <span className="plt-mono rounded-xs border border-[#aaaaaa]/20 bg-[#1e2124] px-1 text-[10px] text-[#767676]">
            #{snapshot.cycle_count}
          </span>
        )}
        {onExpand && (
          <Tooltip label={t("ui.fsm.expand_graph")}>
            <button
              type="button"
              aria-label={t("ui.fsm.expand_graph")}
              onClick={() => onExpand(snapshot)}
              className="inline-flex h-5 w-5 items-center justify-center rounded-xs text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              <Maximize2 className="h-3 w-3" />
            </button>
          </Tooltip>
        )}
      </div>
    </div>
  );
}
