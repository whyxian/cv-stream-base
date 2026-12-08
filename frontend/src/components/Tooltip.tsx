import type { ReactNode } from "react";
import clsx from "clsx";

export interface TooltipProps {
  /** 悬停时展示的提示文案 */
  label: string;
  /** 气泡水平对齐方式（靠右边缘的按钮建议用 right，避免超出容器或视口被裁切；placement="right" 时自动垂直居中） */
  align?: "center" | "right" | "left";
  /** 气泡弹出方向 */
  placement?: "bottom" | "top" | "right";
  children: ReactNode;
}

/**
 * Palantir Gotham 战术风即时悬停提示组件（纯 CSS group-hover，零延迟、零额外依赖）。
 */
export function Tooltip({
  label,
  align = "right",
  placement = "bottom",
  children,
}: TooltipProps) {
  return (
    <span className="group/tip relative inline-flex">
      {children}
      <span
        role="tooltip"
        className={clsx(
          "pointer-events-none absolute z-50 whitespace-nowrap rounded-[2px] border border-[#aaaaaa]/45 bg-[#141619] px-2 py-1 text-[11px] font-medium text-white shadow-[0_4px_12px_rgba(0,0,0,0.6)] opacity-0 transition-opacity duration-100 group-hover/tip:opacity-100",
          placement === "bottom" && "top-full mt-1.5",
          placement === "top" && "bottom-full mb-1.5",
          placement === "right" && "left-full top-1/2 ml-2.5 -translate-y-1/2",
          placement !== "right" && align === "right" && "right-0",
          placement !== "right" && align === "left" && "left-0",
          placement !== "right" && align === "center" && "left-1/2 -translate-x-1/2",
        )}
      >
        {label}
      </span>
    </span>
  );
}
