import { useId, useMemo } from "react";
import type { RuleStateSnapshot, StateMachineSpec } from "../../types";
import { computeFsmLayout } from "./fsmLayout";

export interface RuleStateSvgGraphProps {
  spec: StateMachineSpec;
  snapshot: RuleStateSnapshot;
  className?: string;
}

interface NodeCardStyle {
  fill: string;
  stroke: string;
  labelColor: string;
  idColor: string;
  dotColor: string;
}

function getNodeCardStyle(
  isCurrent: boolean,
  isFault: boolean,
  isCompletedCurrent: boolean,
  isVisited: boolean,
): NodeCardStyle {
  if (isFault) {
    return {
      fill: "rgba(255, 65, 54, 0.16)",
      stroke: "#ff4136",
      labelColor: "#ff857e",
      idColor: "#ff4136",
      dotColor: "#ff4136",
    };
  }
  if (isCurrent) {
    return {
      fill: "#141619",
      stroke: isCompletedCurrent ? "#3d8b68" : "#ffffff",
      labelColor: "#ffffff",
      idColor: "#3d8b68",
      dotColor: "#3d8b68",
    };
  }
  if (isVisited) {
    return {
      fill: "rgba(43, 89, 69, 0.25)",
      stroke: "#2b5945",
      labelColor: "#9ad9bc",
      idColor: "#3d8b68",
      dotColor: "#3d8b68",
    };
  }
  return {
    fill: "#141619",
    stroke: "rgba(170, 170, 170, 0.28)",
    labelColor: "#767676",
    idColor: "#767676",
    dotColor: "var(--plt-graphite)",
  };
}

/**
 * 纯 SVG 后处理状态机拓扑图（Palantir Gotham 暗色战术风）：
 * 支持线性 SOP 横向排列，以及未来条件分支与异常回退弧线的自动分层渲染。
 */
export function RuleStateSvgGraph({ spec, snapshot, className }: RuleStateSvgGraphProps) {
  const layout = useMemo(() => computeFsmLayout(spec), [spec]);

  const visitedSet = useMemo(() => new Set(snapshot.visited_states), [snapshot.visited_states]);
  const visitedEdgeSet = useMemo(() => {
    const pairs = new Set<string>();
    const list = snapshot.visited_states;
    for (let i = 0; i < list.length - 1; i += 1) {
      pairs.add(`${list[i]}->${list[i + 1]}`);
    }
    return pairs;
  }, [snapshot.visited_states]);

  const reactId = useId();
  const markerPrefix = `fsm-${reactId.replace(/[^a-zA-Z0-9_-]/g, "_")}`;

  return (
    <div className={className}>
      <svg
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        className="h-auto w-full select-none overflow-visible"
        role="img"
        aria-label={snapshot.rule_name}
      >
        <defs>
          <marker
            id={`${markerPrefix}-arrow-muted`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#767676" />
          </marker>
          <marker
            id={`${markerPrefix}-arrow-active`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#3d8b68" />
          </marker>
          <marker
            id={`${markerPrefix}-arrow-rollback`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#d4a017" />
          </marker>
        </defs>

        {/* 1) 有向流转边：已走过路径亮森林绿，回退边用虚线琥珀色 */}
        {layout.edges.map((item, idx) => {
          const edgePair = `${item.edge.from_id}->${item.edge.to_id}`;
          const edgeKey = `${edgePair}#${idx}`;
          const isTraversed = visitedEdgeSet.has(edgePair);
          const stroke = item.isRollback
            ? "#d4a017"
            : isTraversed
              ? "#3d8b68"
              : "var(--plt-graphite)";
          const markerId = item.isRollback
            ? `${markerPrefix}-arrow-rollback`
            : isTraversed
              ? `${markerPrefix}-arrow-active`
              : `${markerPrefix}-arrow-muted`;

          return (
            <g key={edgeKey}>
              <path
                d={item.path}
                fill="none"
                stroke={stroke}
                strokeWidth={isTraversed ? 1.6 : 1.1}
                strokeDasharray={item.isRollback ? "3 3" : undefined}
                markerEnd={`url(#${markerId})`}
              />
              {item.edge.label && (
                <text
                  x={item.labelX}
                  y={item.labelY}
                  textAnchor="middle"
                  fill={item.isRollback ? "#d4a017" : "#aaaaaa"}
                  fontSize="9"
                  className="plt-mono"
                >
                  {item.edge.label}
                </text>
              )}
            </g>
          );
        })}

        {/* 2) 状态机节点卡片：区分未到达、已完成、当前执行中与超时/故障态 */}
        {layout.nodes.map(({ node, x, y, width, height }) => {
          const isCurrent = node.id === snapshot.current_state;
          const isFault = isCurrent && snapshot.status === "fault";
          const isCompletedCurrent = isCurrent && snapshot.status === "completed";
          const isVisited = !isCurrent && visitedSet.has(node.id);
          const { fill, stroke, labelColor, idColor, dotColor } = getNodeCardStyle(
            isCurrent,
            isFault,
            isCompletedCurrent,
            isVisited,
          );

          return (
            <g key={node.id}>
              <title>{`${node.id} · ${node.label}`}</title>
              <rect
                x={x}
                y={y}
                width={width}
                height={height}
                rx={2}
                ry={2}
                fill={fill}
                stroke={stroke}
                strokeWidth={isCurrent ? 1.5 : 1}
              />
              {/* 顶部微状态点 */}
              <circle cx={x + 9} cy={y + 11} r={2.5} fill={dotColor} />
              <text
                x={x + 16}
                y={y + 14}
                fill={idColor}
                fontSize="9"
                fontWeight="600"
                className="plt-mono"
              >
                {node.id}
              </text>
              {node.camera_hint && (
                <text
                  x={x + width - 5}
                  y={y + 13}
                  textAnchor="end"
                  fill="#767676"
                  fontSize="8"
                  className="plt-mono"
                >
                  {node.camera_hint}
                </text>
              )}
              <text
                x={x + width / 2}
                y={y + 29}
                textAnchor="middle"
                fill={labelColor}
                fontSize="10.5"
                fontWeight={isCurrent ? "600" : "500"}
              >
                {(() => {
                  const isAscii = /^[\x20-\x7E]+$/.test(node.label);
                  const maxChars = isAscii ? 11 : 6;
                  return node.label.length > maxChars
                    ? `${node.label.slice(0, maxChars - 1)}…`
                    : node.label;
                })()}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
