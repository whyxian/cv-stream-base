import { useState } from "react";
import { useI18n } from "../../i18n";
import type { StatsTrendPoint } from "../../types";

export interface StatsTrendChartProps {
  points: StatsTrendPoint[];
}

/**
 * 纯 SVG 轻量分组柱状趋势图（合规 #3d8b68 vs 不合规 #ff4136）：
 * 零重型图表库依赖，悬浮单组展示精确数值。
 */
export function StatsTrendChart({ points }: StatsTrendChartProps) {
  const { t } = useI18n();
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  if (points.length === 0) {
    return (
      <div className="flex h-52 items-center justify-center rounded-xs border border-(--plt-hairline) bg-(--plt-floor) text-xs text-(--plt-graphite)">
        {t("ui.stats.trend_empty")}
      </div>
    );
  }

  const maxVal = Math.max(1, ...points.flatMap((p) => [p.compliant, p.non_compliant]));
  const chartH = 150;
  const topPad = 16;
  const bottomPad = 42;
  const slotW = Math.max(58, Math.floor(720 / points.length));
  const svgW = Math.max(480, points.length * slotW + 48);
  const barW = Math.min(18, Math.max(10, Math.floor((slotW - 18) / 2)));

  const hovered = hoveredIdx !== null ? points[hoveredIdx] : null;

  return (
    <div className="space-y-2 rounded-xs border border-(--plt-hairline) bg-(--plt-floor) p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1.5 text-(--plt-silver)">
            <span className="h-2.5 w-2.5 rounded-[2px] bg-(--plt-accent-bright)" />
            {t("ui.stats.legend_compliant")}
          </span>
          <span className="inline-flex items-center gap-1.5 text-(--plt-silver)">
            <span className="h-2.5 w-2.5 rounded-[2px] bg-(--plt-error)" />
            {t("ui.stats.legend_non_compliant")}
          </span>
        </div>
        {hovered && (
          <div className="plt-mono text-[11px] text-white">
            {hovered.biz_date} · {hovered.shift_name} —{" "}
            <span className="text-(--plt-accent-bright)">
              {t("ui.stats.legend_compliant")}: {hovered.compliant}
            </span>{" "}
            /{" "}
            <span className="text-(--plt-error)">
              {t("ui.stats.legend_non_compliant")}: {hovered.non_compliant}
            </span>
          </div>
        )}
      </div>

      <div className="overflow-x-auto">
        <svg
          width={svgW}
          height={chartH + topPad + bottomPad}
          viewBox={`0 0 ${svgW} ${chartH + topPad + bottomPad}`}
          className="block min-w-full"
        >
          <title>{t("ui.stats.trend_title")}</title>
          {(maxVal <= 1 ? [0, 1] : [0, 0.5, 1]).map((ratio) => {
            const y = topPad + chartH * (1 - ratio);
            const label = Math.round(maxVal * ratio);
            return (
              <g key={ratio}>
                <line
                  x1={32}
                  y1={y}
                  x2={svgW - 12}
                  y2={y}
                  stroke="rgba(170,170,170,0.14)"
                  strokeDasharray={ratio === 0 ? undefined : "3 3"}
                />
                <text
                  x={26}
                  y={y + 3}
                  textAnchor="end"
                  className="fill-(--plt-graphite) text-[10px]"
                >
                  {label}
                </text>
              </g>
            );
          })}

          {points.map((pt, idx) => {
            const centerX = 40 + idx * slotW + slotW / 2;
            const cH =
              pt.compliant > 0
                ? Math.min(chartH, Math.max(2, (pt.compliant / maxVal) * chartH))
                : 0;
            const ncH =
              pt.non_compliant > 0
                ? Math.min(chartH, Math.max(2, (pt.non_compliant / maxVal) * chartH))
                : 0;
            const isActive = hoveredIdx === idx;
            const shortDate = pt.biz_date.slice(5);
            return (
              <g
                key={`${pt.biz_date}-${pt.shift_id}`}
                onMouseEnter={() => setHoveredIdx(idx)}
                onMouseLeave={() => setHoveredIdx(null)}
                className="cursor-pointer"
              >
                {isActive && (
                  <rect
                    x={centerX - slotW / 2 + 4}
                    y={topPad - 4}
                    width={slotW - 8}
                    height={chartH + 8}
                    rx={2}
                    fill="rgba(255,255,255,0.04)"
                  />
                )}
                <rect
                  x={centerX - barW - 2}
                  y={topPad + chartH - cH}
                  width={barW}
                  height={cH}
                  rx={1.5}
                  fill="#3d8b68"
                />
                <rect
                  x={centerX + 2}
                  y={topPad + chartH - ncH}
                  width={barW}
                  height={ncH}
                  rx={1.5}
                  fill="#ff4136"
                />
                <text
                  x={centerX}
                  y={topPad + chartH + 16}
                  textAnchor="middle"
                  className="fill-(--plt-silver) text-[10px]"
                >
                  {shortDate}
                </text>
                <text
                  x={centerX}
                  y={topPad + chartH + 30}
                  textAnchor="middle"
                  className="fill-(--plt-graphite) text-[9px]"
                >
                  {pt.shift_name.slice(0, 6)}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
