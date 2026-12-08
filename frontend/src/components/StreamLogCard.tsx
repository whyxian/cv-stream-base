import clsx from "clsx";
import { PanelBottomClose, PanelBottomOpen } from "lucide-react";
import { useState } from "react";
import { useI18n } from "../i18n";
import { BizLogPanel } from "./BizLogPanel";
import { StreamPlayer } from "./StreamPlayer";
import { Tooltip } from "./Tooltip";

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
  // 1) 控制专属日志区的展开/收起状态，兼顾单工位盯屏与多卡同屏时的可视面积
  const { t } = useI18n();
  const [logCollapsed, setLogCollapsed] = useState(defaultLogCollapsed);

  return (
    <div
      className={clsx(
        "flex gap-2 rounded-[2px] border border-[#aaaaaa]/25 bg-[#1e2124]/60 p-2",
        orientation === "horizontal" ? "flex-row" : "flex-col",
        className,
      )}
    >
      {/* 2) 复用通用 StreamPlayer，通过 headerExtra 插槽注入日志折叠开关，不侵入播放器内部逻辑 */}
      <StreamPlayer
        streamId={streamId}
        showSelector={showSelector}
        onSelectStream={onSelectStream}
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
