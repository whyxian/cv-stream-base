import clsx from "clsx";
import {
  type CSSProperties,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";

export interface TooltipProps {
  /** 悬停时展示的提示文案 */
  label: string;
  /** 气泡水平对齐方式（靠右边缘的按钮建议用 right，避免超出容器或视口被裁切；placement="right" 时自动垂直居中） */
  align?: "center" | "right" | "left";
  /** 气泡弹出方向 */
  placement?: "bottom" | "top" | "right";
  children: ReactNode;
}

const VIEWPORT_PADDING = 8;
const TRIGGER_GAP = 6;

/**
 * Palantir Gotham 战术风即时悬停提示组件。
 * 通过 createPortal 挂载到 document.body 并基于 getBoundingClientRect() 自动做视口边界钳制，
 * 避免被 overflow-hidden 容器裁切。
 */
export function Tooltip({ label, align = "right", placement = "bottom", children }: TooltipProps) {
  const tooltipId = useId();
  const triggerRef = useRef<HTMLSpanElement | null>(null);
  const tipRef = useRef<HTMLSpanElement | null>(null);
  const [visible, setVisible] = useState(false);
  const [coords, setCoords] = useState<{ left: number; top: number } | null>(null);

  const hide = useCallback(() => {
    setVisible(false);
    setCoords(null);
  }, []);

  const show = useCallback(() => {
    if (triggerRef.current?.querySelector("[disabled], [aria-disabled='true']")) {
      return;
    }
    setVisible(true);
  }, []);

  useEffect(() => {
    if (!visible) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") hide();
    };
    const onViewportChange = () => hide();
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("scroll", onViewportChange, true);
    window.addEventListener("resize", onViewportChange);

    // 监听触发元素被动态禁用时立即隐藏提示，避免禁用按钮吞掉 mouseleave 导致悬停气泡残留
    const triggerEl = triggerRef.current;
    const observer =
      triggerEl && typeof MutationObserver !== "undefined"
        ? new MutationObserver(() => {
            if (triggerEl.querySelector("[disabled], [aria-disabled='true']")) {
              hide();
            }
          })
        : null;
    if (triggerEl && observer) {
      observer.observe(triggerEl, {
        attributes: true,
        subtree: true,
        attributeFilter: ["disabled", "aria-disabled"],
      });
    }

    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("scroll", onViewportChange, true);
      window.removeEventListener("resize", onViewportChange);
      observer?.disconnect();
    };
  }, [visible, hide]);

  useLayoutEffect(() => {
    void label;
    if (!visible || !triggerRef.current || !tipRef.current) return;

    const triggerRect = triggerRef.current.getBoundingClientRect();
    const tipRect = tipRef.current.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let left = 0;
    let top = 0;

    if (placement === "right") {
      const rightSpace = vw - triggerRect.right - TRIGGER_GAP - VIEWPORT_PADDING;
      const leftSpace = triggerRect.left - TRIGGER_GAP - VIEWPORT_PADDING;
      left =
        rightSpace >= tipRect.width || rightSpace >= leftSpace
          ? triggerRect.right + TRIGGER_GAP
          : triggerRect.left - tipRect.width - TRIGGER_GAP;
      top = triggerRect.top + triggerRect.height / 2 - tipRect.height / 2;
    } else {
      const bottomFits = triggerRect.bottom + TRIGGER_GAP + tipRect.height <= vh - VIEWPORT_PADDING;
      const topFits = triggerRect.top - TRIGGER_GAP - tipRect.height >= VIEWPORT_PADDING;
      const effectivePlacement =
        placement === "bottom"
          ? bottomFits || !topFits
            ? "bottom"
            : "top"
          : topFits || !bottomFits
            ? "top"
            : "bottom";

      top =
        effectivePlacement === "bottom"
          ? triggerRect.bottom + TRIGGER_GAP
          : triggerRect.top - tipRect.height - TRIGGER_GAP;

      if (align === "left") {
        left = triggerRect.left;
      } else if (align === "right") {
        left = triggerRect.right - tipRect.width;
      } else {
        left = triggerRect.left + triggerRect.width / 2 - tipRect.width / 2;
      }
    }

    const clampedLeft = Math.max(
      VIEWPORT_PADDING,
      Math.min(left, vw - tipRect.width - VIEWPORT_PADDING),
    );
    const clampedTop = Math.max(
      VIEWPORT_PADDING,
      Math.min(top, vh - tipRect.height - VIEWPORT_PADDING),
    );
    setCoords({ left: clampedLeft, top: clampedTop });
  }, [visible, label, placement, align]);

  const style: CSSProperties = coords
    ? { position: "fixed", left: coords.left, top: coords.top, zIndex: 9999 }
    : { position: "fixed", left: -9999, top: -9999, zIndex: 9999, visibility: "hidden" };

  return (
    <span
      ref={triggerRef}
      aria-describedby={visible ? tooltipId : undefined}
      className="inline-flex"
      onMouseEnter={show}
      onMouseLeave={hide}
      onFocus={show}
      onBlur={hide}
    >
      {children}
      {visible &&
        typeof document !== "undefined" &&
        createPortal(
          <span
            id={tooltipId}
            ref={tipRef}
            role="tooltip"
            style={style}
            className={clsx(
              "pointer-events-none whitespace-nowrap rounded-[2px] border border-[#aaaaaa]/45 bg-[#141619] px-2 py-1 text-[11px] font-medium text-white shadow-[0_4px_12px_rgba(0,0,0,0.6)]",
            )}
          >
            {label}
          </span>,
          document.body,
        )}
    </span>
  );
}
