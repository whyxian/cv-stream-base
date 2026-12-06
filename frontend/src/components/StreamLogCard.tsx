import { useState } from "react";
import { PanelBottomClose, PanelBottomOpen } from "lucide-react";
import clsx from "clsx";
import { BizLogPanel } from "./BizLogPanel";
import { StreamPlayer } from "./StreamPlayer";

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
  const [logCollapsed, setLogCollapsed] = useState(defaultLogCollapsed);

  return (
    <div
      className={clsx(
        "flex gap-2 rounded-[2px] border border-[#aaaaaa]/25 bg-[#1e2124]/60 p-2",
        orientation === "horizontal" ? "flex-row" : "flex-col",
        className,
      )}
    >
      <StreamPlayer
        streamId={streamId}
        showSelector={showSelector}
        onSelectStream={onSelectStream}
        className={orientation === "horizontal" ? "flex-[3]" : "aspect-video"}
        headerExtra={
          <button
            type="button"
            title={logCollapsed ? "展开专属日志框" : "收起专属日志框"}
            onClick={() => setLogCollapsed((v) => !v)}
            className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
          >
            {logCollapsed ? (
              <PanelBottomOpen className="h-3.5 w-3.5" />
            ) : (
              <PanelBottomClose className="h-3.5 w-3.5" />
            )}
          </button>
        }
      />

      {!logCollapsed && (
        <BizLogPanel
          mode="fixed"
          streamId={streamId ?? undefined}
          title="专属运行日志"
          compact
          className={orientation === "horizontal" ? "min-w-[260px] flex-[2]" : "h-56"}
        />
      )}
    </div>
  );
}
