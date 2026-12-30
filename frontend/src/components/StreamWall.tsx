import clsx from "clsx";
import { Grid2x2, Grid3x3, LayoutPanelLeft, Square } from "lucide-react";
import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { type MessageKey, useI18n } from "../i18n";
import { useStreamStore } from "../stores/useStreamStore";
import { useVoiceStore } from "../stores/useVoiceStore";
import type { WallLayout } from "../types";
import { SegmentedTabs } from "./SegmentedTabs";
import { StreamPlayer } from "./StreamPlayer";

export interface StreamWallProps {
  defaultLayout?: WallLayout;
  activeStreamId: string | null;
  onActiveStreamChange?: (streamId: string | null) => void;
  renderCellOverlay?: (streamId: string | null) => ReactNode;
  className?: string;
}

const LAYOUT_OPTIONS: Array<{
  id: WallLayout;
  labelKey: MessageKey;
  slots: number;
  icon: typeof Square;
}> = [
  { id: "1x1", labelKey: "ui.wall.layout_1x1", slots: 1, icon: Square },
  { id: "2x2", labelKey: "ui.wall.layout_2x2", slots: 4, icon: Grid2x2 },
  { id: "1+5", labelKey: "ui.wall.layout_1_5", slots: 6, icon: LayoutPanelLeft },
  { id: "3x3", labelKey: "ui.wall.layout_3x3", slots: 9, icon: Grid3x3 },
];

// 1+5 布局中，除左上 2x2 焦点大格外的其余 5 个周边小格显式网格坐标
const SECONDARY_1P5_POSITIONS = [
  "col-start-3 row-start-1",
  "col-start-3 row-start-2",
  "col-start-1 row-start-3",
  "col-start-2 row-start-3",
  "col-start-3 row-start-3",
] as const;

const WALL_PREFS_STORAGE_KEY = "cv_stream_wall_prefs";
const VALID_LAYOUTS: readonly WallLayout[] = ["1x1", "2x2", "1+5", "3x3"];

interface PersistedWallPrefs {
  layout: WallLayout;
  heroSlot: number;
  slotBindings: Array<string | null>;
}

function loadWallPrefs(defaultLayout: WallLayout): PersistedWallPrefs {
  try {
    const raw = window.localStorage.getItem(WALL_PREFS_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<PersistedWallPrefs>;
      const layout =
        parsed.layout && (VALID_LAYOUTS as readonly string[]).includes(parsed.layout)
          ? parsed.layout
          : defaultLayout;
      const heroSlot =
        typeof parsed.heroSlot === "number" &&
        Number.isInteger(parsed.heroSlot) &&
        parsed.heroSlot >= 0
          ? parsed.heroSlot
          : 0;
      const slotBindings = Array.isArray(parsed.slotBindings)
        ? parsed.slotBindings.map((item) => (typeof item === "string" ? item : null))
        : [];
      return { layout, heroSlot, slotBindings };
    }
  } catch {
    // 忽略 localStorage 不可用场景
  }
  return { layout: defaultLayout, heroSlot: 0, slotBindings: [] };
}

function saveWallPrefs(prefs: PersistedWallPrefs): void {
  try {
    window.localStorage.setItem(WALL_PREFS_STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // 忽略持久化异常
  }
}

function animateFlipCell(el: HTMLDivElement, prev: DOMRect, isHero: boolean): (() => void) | null {
  const next = el.getBoundingClientRect();
  if (next.width === 0 || next.height === 0) return null;

  const dx = prev.left - next.left;
  const dy = prev.top - next.top;
  const sx = prev.width / next.width;
  const sy = prev.height / next.height;
  if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(sx - 1) < 0.01 && Math.abs(sy - 1) < 0.01) {
    return null;
  }

  el.style.transformOrigin = "top left";
  el.style.transition = "none";
  el.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${sx}, ${sy})`;
  el.style.zIndex = isHero ? "20" : "10";
  el.style.willChange = "transform";
  void el.offsetWidth;

  let raf2 = 0;
  const raf1 = window.requestAnimationFrame(() => {
    raf2 = window.requestAnimationFrame(() => {
      el.style.transition = "transform 360ms cubic-bezier(0.22, 1, 0.36, 1)";
      el.style.transform = "translate3d(0, 0, 0) scale(1, 1)";
    });
  });

  const resetStyle = () => {
    el.style.transition = "";
    el.style.transform = "";
    el.style.transformOrigin = "";
    el.style.zIndex = "";
    el.style.willChange = "";
  };

  const onEnd = (e: TransitionEvent) => {
    if (e.propertyName === "transform") {
      resetStyle();
      el.removeEventListener("transitionend", onEnd);
    }
  };
  el.addEventListener("transitionend", onEnd);
  const timer = window.setTimeout(() => {
    resetStyle();
    el.removeEventListener("transitionend", onEnd);
  }, 420);

  return () => {
    window.cancelAnimationFrame(raf1);
    window.cancelAnimationFrame(raf2);
    window.clearTimeout(timer);
    el.removeEventListener("transitionend", onEnd);
    resetStyle();
  };
}

function animateEnterCell(el: HTMLDivElement): () => void {
  el.style.transition = "none";
  el.style.opacity = "0";
  el.style.transform = "scale(0.95)";
  el.style.willChange = "transform, opacity";
  void el.offsetWidth;

  let raf2 = 0;
  const raf1 = window.requestAnimationFrame(() => {
    raf2 = window.requestAnimationFrame(() => {
      el.style.transition =
        "transform 300ms cubic-bezier(0.22, 1, 0.36, 1), opacity 260ms ease-out";
      el.style.opacity = "1";
      el.style.transform = "scale(1)";
    });
  });

  const resetStyle = () => {
    el.style.transition = "";
    el.style.opacity = "";
    el.style.transform = "";
    el.style.willChange = "";
  };

  const onEnd = (e: TransitionEvent) => {
    if (e.propertyName === "transform" || e.propertyName === "opacity") {
      resetStyle();
      el.removeEventListener("transitionend", onEnd);
    }
  };
  el.addEventListener("transitionend", onEnd);
  const timer = window.setTimeout(() => {
    resetStyle();
    el.removeEventListener("transitionend", onEnd);
  }, 420);

  return () => {
    window.cancelAnimationFrame(raf1);
    window.cancelAnimationFrame(raf2);
    window.clearTimeout(timer);
    el.removeEventListener("transitionend", onEnd);
    resetStyle();
  };
}

/**
 * 通用多画面视频墙组件（Palantir Gotham 暗色战术风）：
 * 支持 1x1 / 2x2 / 1+5 / 3x3 布局切换、单格自由绑流、
 * 1+5 模式下点击小画面丝滑 FLIP 动画切为焦点（零 WebRTC 重连）、双击放大还原以及焦点联动。
 */
export function StreamWall({
  defaultLayout = "2x2",
  activeStreamId,
  onActiveStreamChange,
  renderCellOverlay,
  className,
}: StreamWallProps) {
  const { t } = useI18n();
  const streams = useStreamStore((s) => s.streams);
  const streamsInitialized = useStreamStore((s) => s.initialized);
  const initialPrefsRef = useRef<PersistedWallPrefs | null>(null);
  if (initialPrefsRef.current === null) {
    initialPrefsRef.current = loadWallPrefs(defaultLayout);
  }
  const [layout, setLayout] = useState<WallLayout>(initialPrefsRef.current.layout);
  const [maximizedSlot, setMaximizedSlot] = useState<number | null>(null);
  const [heroSlot, setHeroSlot] = useState<number>(initialPrefsRef.current.heroSlot);
  const [slotBindings, setSlotBindings] = useState<Array<string | null>>(
    initialPrefsRef.current.slotBindings,
  );

  // FLIP 动画所需：记录每个槽位容器 DOM 及其切换前的坐标尺寸
  const cellRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const prevRectsRef = useRef<Map<number, DOMRect> | null>(null);
  const activeFlipCleanupsRef = useRef<Array<() => void>>([]);

  const slotCount = LAYOUT_OPTIONS.find((item) => item.id === layout)?.slots ?? 4;

  // 1) 必须等待首轮 /api/streams 返回（streamsInitialized=true）后再初始化或清理失效流，
  //    防止冷启动 streams=[] 时把槽位全部写死为 null 导致刷新后视频墙空白
  useEffect(() => {
    if (!streamsInitialized) return;
    const validIds = new Set(streams.map((s) => s.stream_id));
    setSlotBindings((prev) => {
      const targetLen = Math.max(prev.length, slotCount);
      if (prev.length === 0) {
        return Array.from({ length: targetLen }, (_, idx) => streams[idx]?.stream_id ?? null);
      }
      const cleaned = prev.map((existing) =>
        existing !== null && !validIds.has(existing) ? null : existing,
      );
      if (cleaned.length >= targetLen) {
        return cleaned;
      }
      const alreadyBound = new Set(cleaned.filter((id): id is string => id !== null));
      const unassigned = streams.map((s) => s.stream_id).filter((id) => !alreadyBound.has(id));
      let nextUnassignedIdx = 0;
      return Array.from({ length: targetLen }, (_, idx) => {
        if (idx < cleaned.length) {
          return cleaned[idx];
        }
        const candidate = unassigned[nextUnassignedIdx] ?? null;
        if (candidate !== null) nextUnassignedIdx += 1;
        return candidate;
      });
    });
    setHeroSlot((cur) => (cur >= slotCount ? 0 : cur));
  }, [slotCount, streams, streamsInitialized]);

  // 1.05) 持久化用户的宫格布局、焦点槽位与各格绑流配置，刷新页面后无感恢复
  useEffect(() => {
    if (!streamsInitialized) return;
    saveWallPrefs({ layout, heroSlot, slotBindings });
  }, [layout, heroSlot, slotBindings, streamsInitialized]);

  // 1.1) 同步派生当前布局实际展示的槽位数组，避免依赖 useEffect 异步裁剪导致切到 1x1 时 FLIP 动画丢失
  const visibleSlots = Array.from({ length: slotCount }, (_, idx) => {
    if (idx < slotBindings.length && slotBindings[idx] !== undefined) {
      return slotBindings[idx];
    }
    return streams[idx]?.stream_id ?? null;
  });

  // 1.2) 同步当前实际上墙可见的流 ID 至语音 store，支撑「仅上墙画面」播报范围过滤
  const displayedStreamIdsKey = (
    maximizedSlot !== null ? [visibleSlots[maximizedSlot] ?? null] : visibleSlots
  )
    .filter((id): id is string => Boolean(id))
    .join("\0");
  useEffect(() => {
    const ids = displayedStreamIdsKey ? displayedStreamIdsKey.split("\0") : [];
    useVoiceStore.getState().setVisibleStreamIds(ids);
  }, [displayedStreamIdsKey]);

  // 2) FLIP 四步平滑动画（First -> Last -> Invert -> Play）：
  //    切布局、1+5 切焦点或双击放大/还原时，仅通过 CSS transform 过渡位移和缩放，
  //    全程不卸载重建各槽位内的 StreamPlayer，从而避免 WebRTC 断流与重新协商。
  useEffect(() => {
    return () => {
      for (const fn of activeFlipCleanupsRef.current) fn();
      activeFlipCleanupsRef.current = [];
    };
  }, []);

  useLayoutEffect(() => {
    void layout;
    void maximizedSlot;
    const prevRects = prevRectsRef.current;
    if (!prevRects) return;
    prevRectsRef.current = null;

    for (const fn of activeFlipCleanupsRef.current) fn();
    const cleanups: Array<() => void> = [];

    cellRefs.current.forEach((el, idx) => {
      const prev = prevRects.get(idx);
      if (prev) {
        const cleanup = animateFlipCell(el, prev, idx === heroSlot);
        if (cleanup) cleanups.push(cleanup);
      } else {
        cleanups.push(animateEnterCell(el));
      }
    });

    activeFlipCleanupsRef.current = cleanups;
  }, [heroSlot, layout, maximizedSlot]);

  // FLIP 第 1 步（First）：在触发会改变网格排布的状态更新前，快照记录每个槽位当前的屏幕坐标与尺寸
  const snapshotRects = () => {
    const rects = new Map<number, DOMRect>();
    cellRefs.current.forEach((el, idx) => {
      rects.set(idx, el.getBoundingClientRect());
    });
    prevRectsRef.current = rects;
  };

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

  // 3) 点击槽位同步外部焦点流；在 1+5 模式下点击非焦点小格，先快照坐标再切换 heroSlot 触发 FLIP 放大
  const handleFocusCell = (idx: number, boundStreamId: string | null) => {
    onActiveStreamChange?.(boundStreamId);
    if (layout === "1+5" && maximizedSlot === null && idx !== heroSlot) {
      snapshotRects();
      setHeroSlot(idx);
    }
  };

  const gridClass =
    maximizedSlot !== null || layout === "1x1"
      ? "grid-cols-1 grid-rows-1"
      : layout === "2x2"
        ? "grid-cols-2 grid-rows-2"
        : "grid-cols-3 grid-rows-3";

  // 4) 1+5 模式下按槽位序号计算其余 5 个周边小格的显式网格位置，防止切焦点时自动流排造成格子跳序
  const secondaryOrder = visibleSlots.map((_, idx) => idx).filter((idx) => idx !== heroSlot);

  return (
    <div className={clsx("flex h-full min-h-0 flex-col gap-2", className)}>
      {/* 视频墙顶部工具栏（Palantir /0.1 十进制章节索引 + 1px 细线框） */}
      <div className="flex items-center justify-between rounded-xs border border-[#aaaaaa]/25 bg-[#1e2124] px-3 py-2">
        <div className="flex items-center gap-2.5 text-xs">
          <span className="plt-mono text-[11px] text-[#767676]">/0.1</span>
          <span className="font-semibold tracking-[0.02em] text-white">{t("ui.wall.title")}</span>
          <span className="plt-mono border border-[#aaaaaa]/20 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa]">
            CHANNELS: {streams.length}
          </span>
          {layout === "1+5" && maximizedSlot === null && (
            <span className="hidden border-l border-[#aaaaaa]/25 pl-2.5 text-[11px] text-[#aaaaaa] md:inline">
              {t("ui.wall.focus_hint")}
            </span>
          )}
          {maximizedSlot !== null && (
            <button
              type="button"
              onClick={() => {
                snapshotRects();
                setMaximizedSlot(null);
              }}
              className="rounded-[3px] border border-white/60 bg-white/10 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-white/20"
            >
              {t("ui.wall.exit_zoom")}
            </button>
          )}
        </div>

        {/* 双击任意画面放大（maximizedSlot !== null）时，同步高亮“单画面”Tab，与当前单屏视觉状态保持一致 */}
        <SegmentedTabs
          value={maximizedSlot !== null ? "1x1" : layout}
          measureKey={t}
          buttonClassName="gap-1 px-2 py-1 text-xs"
          activeTextClassName="text-[#1e2124]"
          inactiveTextClassName="text-[#aaaaaa] hover:text-white"
          items={LAYOUT_OPTIONS.map((opt) => {
            const Icon = opt.icon;
            return {
              id: opt.id,
              icon: <Icon className="h-3.5 w-3.5" />,
              label: <span className="hidden sm:inline">{t(opt.labelKey)}</span>,
            };
          })}
          onChange={(nextId) => {
            snapshotRects();
            const nextSlots = LAYOUT_OPTIONS.find((item) => item.id === nextId)?.slots ?? 4;
            if (heroSlot >= nextSlots) setHeroSlot(0);
            setMaximizedSlot(null);
            setLayout(nextId);
          }}
        />
      </div>

      {/* 多画面网格区域 */}
      <div className={clsx("relative grid min-h-0 flex-1 gap-2", gridClass)}>
        {visibleSlots.map((boundStreamId, idx) => {
          const isHidden = maximizedSlot !== null && maximizedSlot !== idx;

          let placementClass = "";
          const is1p5 = layout === "1+5" && maximizedSlot === null;
          const isPrimaryHero = is1p5 && idx === heroSlot;
          if (is1p5) {
            if (isPrimaryHero) {
              placementClass = "col-start-1 col-span-2 row-start-1 row-span-2";
            } else {
              const secIdx = secondaryOrder.indexOf(idx);
              placementClass = SECONDARY_1P5_POSITIONS[secIdx] ?? "";
            }
          }

          return (
            // 关键：以固定槽位索引 idx 作为 key，配合 FLIP 动画与 CSS hidden 确保切焦点/放大时底层 WebRTC 实例不销毁重建
            <div
              key={idx}
              aria-hidden={isHidden || undefined}
              ref={(node) => {
                if (node) {
                  cellRefs.current.set(idx, node);
                } else {
                  cellRefs.current.delete(idx);
                }
              }}
              className={clsx(
                "min-h-0 min-w-0",
                isHidden && "hidden",
                is1p5 && !isPrimaryHero && "cursor-pointer",
                placementClass,
              )}
            >
              <StreamPlayer
                streamId={boundStreamId}
                showSelector
                onSelectStream={(id) => handleAssignSlot(idx, id)}
                isActive={
                  is1p5 ? isPrimaryHero : Boolean(boundStreamId && boundStreamId === activeStreamId)
                }
                onFocus={() => handleFocusCell(idx, boundStreamId)}
                onDoubleClick={() => {
                  snapshotRects();
                  setMaximizedSlot((cur) => (cur === idx ? null : idx));
                }}
                overlay={renderCellOverlay?.(boundStreamId)}
                compact={layout === "3x3" || (is1p5 && !isPrimaryHero)}
                className="h-full w-full"
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}
