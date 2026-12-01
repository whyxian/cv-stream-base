import { useEffect, useState, type ReactNode } from "react";
import { Grid2x2, Grid3x3, LayoutPanelLeft, Square } from "lucide-react";
import clsx from "clsx";
import { useStreamStore } from "../stores/useStreamStore";
import type { WallLayout } from "../types";
import { StreamPlayer } from "./StreamPlayer";

export interface StreamWallProps {
  defaultLayout?: WallLayout;
  activeStreamId: string | null;
  onActiveStreamChange?: (streamId: string | null) => void;
  renderCellOverlay?: (streamId: string | null) => ReactNode;
  className?: string;
}

const LAYOUT_OPTIONS: Array<{ id: WallLayout; label: string; slots: number; icon: typeof Square }> = [
  { id: "1x1", label: "单画面", slots: 1, icon: Square },
  { id: "2x2", label: "4宫格", slots: 4, icon: Grid2x2 },
  { id: "1+5", label: "1+5焦点", slots: 6, icon: LayoutPanelLeft },
  { id: "3x3", label: "9宫格", slots: 9, icon: Grid3x3 },
];

/**
 * 通用多画面视频墙组件：支持 1x1 / 2x2 / 1+5 / 3x3 布局切换、
 * 单格自由绑流、双击放大还原以及焦点画面联动。
 */
export function StreamWall({
  defaultLayout = "2x2",
  activeStreamId,
  onActiveStreamChange,
  renderCellOverlay,
  className,
}: StreamWallProps) {
  const streams = useStreamStore((s) => s.streams);
  const [layout, setLayout] = useState<WallLayout>(defaultLayout);
  const [maximizedSlot, setMaximizedSlot] = useState<number | null>(null);
  const [slotBindings, setSlotBindings] = useState<Array<string | null>>([]);

  const slotCount = LAYOUT_OPTIONS.find((item) => item.id === layout)?.slots ?? 4;

  // 后端流列表到达后自动填充空余网格槽位
  useEffect(() => {
    setSlotBindings((prev) => {
      const next = Array.from({ length: slotCount }, (_, idx) => {
        if (idx < prev.length && prev[idx] !== undefined) {
          return prev[idx];
        }
        return streams[idx]?.stream_id ?? null;
      });
      return next;
    });
  }, [slotCount, streams]);

  const handleAssignSlot = (slotIdx: number, nextStreamId: string | null) => {
    setSlotBindings((prev) => {
      const copy = [...prev];
      copy[slotIdx] = nextStreamId;
      return copy;
    });
    if (nextStreamId) {
      onActiveStreamChange?.(nextStreamId);
    }
  };

  const gridClass =
    maximizedSlot !== null || layout === "1x1"
      ? "grid-cols-1 grid-rows-1"
      : layout === "2x2"
        ? "grid-cols-2 grid-rows-2"
        : layout === "3x3"
          ? "grid-cols-3 grid-rows-3"
          : "grid-cols-3 grid-rows-3";

  return (
    <div className={clsx("flex h-full min-h-0 flex-col gap-2", className)}>
      {/* 视频墙顶部工具栏 */}
      <div className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-900/70 px-3 py-2">
        <div className="flex items-center gap-2 text-xs text-slate-300">
          <span className="font-semibold text-slate-100">实时视频墙</span>
          <span className="text-slate-500">·</span>
          <span>在线配置 {streams.length} 路</span>
          {maximizedSlot !== null && (
            <button
              type="button"
              onClick={() => setMaximizedSlot(null)}
              className="ml-2 rounded bg-sky-500/20 px-2 py-0.5 text-[11px] font-medium text-sky-300 hover:bg-sky-500/30"
            >
              退出单格放大
            </button>
          )}
        </div>

        <div className="flex items-center gap-1 rounded-lg bg-slate-950 p-1">
          {LAYOUT_OPTIONS.map((opt) => {
            const Icon = opt.icon;
            const active = layout === opt.id && maximizedSlot === null;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  setMaximizedSlot(null);
                  setLayout(opt.id);
                }}
                className={clsx(
                  "inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium transition-colors",
                  active
                    ? "bg-sky-600 text-white"
                    : "text-slate-400 hover:bg-slate-800 hover:text-slate-100",
                )}
              >
                <Icon className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">{opt.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* 多画面网格区域 */}
      <div className={clsx("grid min-h-0 flex-1 gap-2", gridClass)}>
        {slotBindings.map((boundStreamId, idx) => {
          if (maximizedSlot !== null && maximizedSlot !== idx) {
            return null;
          }
          const isPrimaryHero = layout === "1+5" && maximizedSlot === null && idx === 0;
          return (
            <StreamPlayer
              key={idx}
              streamId={boundStreamId}
              showSelector
              onSelectStream={(id) => handleAssignSlot(idx, id)}
              isActive={Boolean(boundStreamId && boundStreamId === activeStreamId)}
              onFocus={() => onActiveStreamChange?.(boundStreamId)}
              onDoubleClick={() =>
                setMaximizedSlot((cur) => (cur === idx ? null : idx))
              }
              overlay={renderCellOverlay?.(boundStreamId)}
              compact={layout === "3x3"}
              className={clsx(isPrimaryHero && "col-span-2 row-span-2")}
            />
          );
        })}
      </div>
    </div>
  );
}
