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
 * 开箱即用的工位复合卡片：将单路 StreamPlayer 与其专属 BizLogPanel 组合在一起，支持日志区折叠。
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
        "flex gap-2 rounded-2xl border border-slate-800/90 bg-slate-900/40 p-2",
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
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-sky-300"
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
          className={orientation === "horizontal" ? "flex-[2] min-w-[260px]" : "h-56"}
        />
      )}
    </div>
  );
}
