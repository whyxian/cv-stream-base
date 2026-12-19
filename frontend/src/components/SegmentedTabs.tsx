import clsx from "clsx";
import { type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

export interface SegmentedTabItem<T extends string> {
  id: T;
  label: ReactNode;
  icon?: ReactNode;
}

export interface SegmentedTabsProps<T extends string> {
  items: ReadonlyArray<SegmentedTabItem<T>>;
  value: T;
  onChange: (id: T) => void;
  role?: "tablist";
  equalWidth?: boolean;
  className?: string;
  indicatorClassName?: string;
  buttonClassName?: string;
  activeTextClassName?: string;
  inactiveTextClassName?: string;
  /** 传入语言、动态文案等依赖，变化时重新测量滑块宽度与偏移。 */
  measureKey?: unknown;
}

/**
 * 通用分段滑动 Tab 切换器：
 * 首次挂载直接落位不闪烁，后续切换通过 transform/width 250ms 缓动平滑滑向目标项，
 * 并通过 ResizeObserver 在窗口缩放或语言切换后自动对齐滑块。
 */
export function SegmentedTabs<T extends string>({
  items,
  value,
  onChange,
  role,
  equalWidth = false,
  className,
  indicatorClassName = "rounded-[3px] bg-white",
  buttonClassName = "px-2.5 py-1 text-xs",
  activeTextClassName = "text-(--plt-surface)",
  inactiveTextClassName = "text-(--plt-silver) hover:text-white",
  measureKey,
}: SegmentedTabsProps<T>) {
  const containerRef = useRef<HTMLDivElement>(null);
  const btnRefs = useRef<Partial<Record<T, HTMLButtonElement | null>>>({});
  const [indicator, setIndicator] = useState({ left: 0, width: 0, ready: false, animated: false });

  const syncIndicator = useCallback(
    (animate: boolean) => {
      const btn = btnRefs.current[value];
      if (!btn) return;
      const left = btn.offsetLeft;
      const width = btn.offsetWidth;
      setIndicator((prev) =>
        prev.left === left && prev.width === width && prev.ready
          ? prev
          : { left, width, ready: true, animated: animate && prev.ready },
      );
    },
    [value],
  );

  useLayoutEffect(() => {
    void measureKey;
    syncIndicator(true);
  }, [syncIndicator, measureKey]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => syncIndicator(false));
    observer.observe(el);
    return () => observer.disconnect();
  }, [syncIndicator]);

  return (
    <div
      ref={containerRef}
      role={role}
      style={
        equalWidth ? { gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` } : undefined
      }
      className={clsx(
        "relative rounded-sm border border-(--plt-hairline) bg-(--plt-floor) p-0.5",
        equalWidth ? "grid gap-0.5" : "inline-flex items-center gap-0.5",
        className,
      )}
    >
      {indicator.ready && (
        <span
          aria-hidden="true"
          style={{
            width: `${indicator.width}px`,
            transform: `translate3d(${indicator.left}px, 0, 0)`,
          }}
          className={clsx(
            "pointer-events-none absolute top-0.5 bottom-0.5 left-0",
            indicatorClassName,
            indicator.animated &&
              "transition-[transform,width] duration-250 ease-[cubic-bezier(0.22,1,0.36,1)]",
          )}
        />
      )}
      {items.map((item) => {
        const active = item.id === value;
        const tabA11yProps =
          role === "tablist" ? { role: "tab" as const, "aria-selected": active } : {};
        return (
          <button
            key={item.id}
            ref={(node) => {
              btnRefs.current[item.id] = node;
            }}
            type="button"
            {...tabA11yProps}
            onClick={() => {
              if (!active) onChange(item.id);
            }}
            className={clsx(
              "relative z-10 inline-flex items-center justify-center gap-1.5 rounded-[3px] font-medium transition-colors duration-200",
              buttonClassName,
              active
                ? indicator.ready
                  ? activeTextClassName
                  : clsx(indicatorClassName, activeTextClassName)
                : inactiveTextClassName,
            )}
          >
            {item.icon}
            {item.label}
          </button>
        );
      })}
    </div>
  );
}
