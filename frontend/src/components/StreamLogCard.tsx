import clsx from "clsx";
import { PanelBottomClose, PanelBottomOpen } from "lucide-react";
import { useEffect, useState } from "react";
import { useI18n } from "../i18n";
import { useRuleStateStore } from "../stores/useRuleStateStore";
import { BizLogPanel } from "./BizLogPanel";
import { StreamPlayer } from "./StreamPlayer";
import { Tooltip } from "./Tooltip";
import { RuleStateSvgGraph } from "./workflow/RuleStateSvgGraph";

export interface StreamLogCardProps {
  streamId: string | null;
  showSelector?: boolean;
  onSelectStream?: (streamId: string | null) => void;
  orientation?: "vertical" | "horizontal";
  defaultLogCollapsed?: boolean;
  className?: string;
}

/**
 * 开箱即用的工位复合卡片（Palantir Gotham 暗色战术风）：
 * 将单路 StreamPlayer 与其专属 BizLogPanel 组合在一起，支持日志区折叠。
 */
export function StreamLogCard({
  streamId,
  showSelector = true,
  onSelectStream,
  orientation = "vertical",
  defaultLogCollapsed = false,
  className,
}: StreamLogCardProps) {
  // 1) 控制专属日志区与状态机拓扑图的展开/收起状态，兼顾单工位盯屏与多卡同屏时的可视面积
  const { t } = useI18n();
  const [logCollapsed, setLogCollapsed] = useState(defaultLogCollapsed);
  const [expandedRuleKey, setExpandedRuleKey] = useState<string | null>(null);
  const statesByKey = useRuleStateStore((s) => s.statesByKey);
  const meta = useRuleStateStore((s) => s.meta);

  useEffect(() => {
    void streamId;
    setExpandedRuleKey(null);
  }, [streamId]);

  const expandedSnapshot = expandedRuleKey ? statesByKey[expandedRuleKey] : undefined;
  const expandedSpec = expandedSnapshot
    ? (expandedSnapshot.scope === "multi" ? meta?.multi_rules : meta?.single_rules)?.find(
        (r) => r.name === expandedSnapshot.rule_name,
      )?.state_machine
    : undefined;

  return (
    <div
      className={clsx(
        "flex gap-2 rounded-xs border border-[#aaaaaa]/25 bg-[#1e2124]/60 p-2",
        orientation === "horizontal" ? "flex-row" : "flex-col",
        className,
      )}
    >
      {/* 2) 复用通用 StreamPlayer，通过 headerExtra 插槽注入日志折叠开关，不侵入播放器内部逻辑 */}
      <StreamPlayer
        streamId={streamId}
        showSelector={showSelector}
        onSelectStream={onSelectStream}
        onExpandRuleState={(snap) =>
          setExpandedRuleKey((prev) => (prev === snap.state_key ? null : snap.state_key))
        }
        className={orientation === "horizontal" ? "flex-[3]" : "aspect-video"}
        headerExtra={
          <Tooltip
            label={logCollapsed ? t("ui.logs.expand_card_log") : t("ui.logs.collapse_card_log")}
          >
            <button
              type="button"
              aria-label={
                logCollapsed ? t("ui.logs.expand_card_log") : t("ui.logs.collapse_card_log")
              }
              onClick={() => setLogCollapsed((v) => !v)}
              className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              {logCollapsed ? (
                <PanelBottomOpen className="h-3.5 w-3.5" />
              ) : (
                <PanelBottomClose className="h-3.5 w-3.5" />
              )}
            </button>
          </Tooltip>
        }
      />

      {/* 2.5) 点击底部进度条展开按钮时，在画面与专属日志框之间原地渲染完整 SVG 状态机拓扑 */}
      {expandedSnapshot && expandedSpec && (
        <div className="rounded-xs border border-[#aaaaaa]/25 bg-[#141619] p-2">
          <RuleStateSvgGraph spec={expandedSpec} snapshot={expandedSnapshot} />
        </div>
      )}

      {/* 3) 绑定同一 streamId 的 fixed 模式紧凑日志框，与上方/左侧画面形成一对一工位联动 */}
      {!logCollapsed && (
        <BizLogPanel
          mode="fixed"
          streamId={streamId ?? undefined}
          title={t("ui.logs.title_card")}
          compact
          className={orientation === "horizontal" ? "min-w-[260px] flex-[2]" : "h-56"}
        />
      )}
    </div>
  );
}
