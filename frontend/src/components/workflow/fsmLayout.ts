import type { StateMachineSpec, StateNodeSpec, StateTransitionSpec } from "../../types";

export interface PositionedFsmNode {
  node: StateNodeSpec;
  col: number;
  row: number;
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PositionedFsmEdge {
  edge: StateTransitionSpec;
  path: string;
  labelX: number;
  labelY: number;
  isRollback: boolean;
}

export interface FsmLayoutResult {
  width: number;
  height: number;
  nodes: PositionedFsmNode[];
  edges: PositionedFsmEdge[];
}

const NODE_W = 86;
const NODE_H = 38;
const COL_GAP = 34;
const ROW_GAP = 26;
const PAD_X = 18;
const PAD_Y = 24;

function computeColumnIndices(spec: StateMachineSpec): Map<string, number> {
  const { nodes, transitions } = spec;
  const colById = new Map<string, number>();
  if (spec.is_linear) {
    nodes.forEach((n, idx) => {
      colById.set(n.id, idx);
    });
    return colById;
  }

  const forwardAdj = new Map<string, string[]>();
  const inDegree = new Map<string, number>();
  for (const n of nodes) {
    forwardAdj.set(n.id, []);
    inDegree.set(n.id, 0);
  }
  for (const e of transitions) {
    if (e.kind === "rollback") continue;
    if (!forwardAdj.has(e.from_id) || !inDegree.has(e.to_id)) continue;
    forwardAdj.get(e.from_id)?.push(e.to_id);
    inDegree.set(e.to_id, (inDegree.get(e.to_id) ?? 0) + 1);
  }

  const queue: string[] = [];
  for (const n of nodes) {
    if ((inDegree.get(n.id) ?? 0) === 0) {
      colById.set(n.id, 0);
      queue.push(n.id);
    }
  }
  if (queue.length === 0) {
    colById.set(nodes[0].id, 0);
    queue.push(nodes[0].id);
  }

  const visitedGuard = new Map<string, number>();
  while (queue.length > 0) {
    const cur = queue.shift();
    if (!cur) break;
    const curCol = colById.get(cur) ?? 0;
    const visitCount = visitedGuard.get(cur) ?? 0;
    if (visitCount > nodes.length) continue;
    visitedGuard.set(cur, visitCount + 1);

    for (const nextId of forwardAdj.get(cur) ?? []) {
      const nextCol = Math.max(colById.get(nextId) ?? 0, curCol + 1);
      if (nextCol !== colById.get(nextId)) {
        colById.set(nextId, nextCol);
        queue.push(nextId);
      }
    }
  }

  // 兜底处理未连通节点
  nodes.forEach((n, idx) => {
    if (!colById.has(n.id)) {
      colById.set(n.id, idx);
    }
  });
  return colById;
}

/**
 * 纯函数 SVG 状态机拓扑布局引擎：
 * - 纯线性流程：单行等距水平排列，视觉紧凑利落；
 * - 条件分支 / 回退流程：按非回退边执行 BFS 拓扑分层，同层分支纵向均分，回退边走顶部平滑弧线。
 */
export function computeFsmLayout(spec: StateMachineSpec): FsmLayoutResult {
  const { nodes, transitions } = spec;
  if (nodes.length === 0) {
    return { width: 200, height: 80, nodes: [], edges: [] };
  }

  // 1) 为每个节点计算拓扑列号（col）：线性直接按顺序，分支图按非回退边 BFS 分层
  const colById = computeColumnIndices(spec);

  // 2) 按列分组并计算每列纵向居中坐标，保证多分支对称排布
  const columns = new Map<number, StateNodeSpec[]>();
  let maxCol = 0;
  for (const n of nodes) {
    const col = colById.get(n.id) ?? 0;
    maxCol = Math.max(maxCol, col);
    const list = columns.get(col) ?? [];
    list.push(n);
    columns.set(col, list);
  }

  let maxRows = 1;
  for (const list of columns.values()) {
    maxRows = Math.max(maxRows, list.length);
  }

  const hasRollback = transitions.some((e) => {
    const fromCol = colById.get(e.from_id) ?? 0;
    const toCol = colById.get(e.to_id) ?? 0;
    return e.kind === "rollback" || toCol <= fromCol;
  });
  const topOffset = hasRollback ? PAD_Y + 20 : PAD_Y;
  const contentHeight = maxRows * NODE_H + (maxRows - 1) * ROW_GAP;
  const totalWidth = PAD_X * 2 + (maxCol + 1) * NODE_W + maxCol * COL_GAP;
  const totalHeight = topOffset + contentHeight + PAD_Y;

  const positionedNodes: PositionedFsmNode[] = [];
  const nodePosById = new Map<string, PositionedFsmNode>();

  for (let col = 0; col <= maxCol; col += 1) {
    const colNodes = columns.get(col) ?? [];
    const colHeight = colNodes.length * NODE_H + Math.max(0, colNodes.length - 1) * ROW_GAP;
    const startY = topOffset + (contentHeight - colHeight) / 2;

    colNodes.forEach((node, row) => {
      const pos: PositionedFsmNode = {
        node,
        col,
        row,
        x: PAD_X + col * (NODE_W + COL_GAP),
        y: startY + row * (NODE_H + ROW_GAP),
        width: NODE_W,
        height: NODE_H,
      };
      positionedNodes.push(pos);
      nodePosById.set(node.id, pos);
    });
  }

  // 3) 生成有向边路径（前向走平滑三次贝塞尔，回退走顶部弧线；同对节点多条平行边自动错开偏移）
  const pairTotals = new Map<string, number>();
  for (const edge of transitions) {
    const pairKey = `${edge.from_id}->${edge.to_id}`;
    pairTotals.set(pairKey, (pairTotals.get(pairKey) ?? 0) + 1);
  }
  const pairSeen = new Map<string, number>();

  const positionedEdges: PositionedFsmEdge[] = [];
  for (const edge of transitions) {
    const src = nodePosById.get(edge.from_id);
    const dst = nodePosById.get(edge.to_id);
    if (!src || !dst) continue;

    const pairKey = `${edge.from_id}->${edge.to_id}`;
    const total = pairTotals.get(pairKey) ?? 1;
    const occIdx = pairSeen.get(pairKey) ?? 0;
    pairSeen.set(pairKey, occIdx + 1);
    const parallelOffset = total > 1 ? (occIdx - (total - 1) / 2) * 12 : 0;

    const isRollback = edge.kind === "rollback" || dst.col <= src.col;
    if (isRollback) {
      const startX = src.x + src.width / 2;
      const startY = src.y;
      const endX = dst.x + dst.width / 2;
      const endY = dst.y;
      const arcY = Math.max(8, Math.min(startY, endY) - 24 - occIdx * 14);
      const path = `M ${startX} ${startY} C ${startX} ${arcY}, ${endX} ${arcY}, ${endX} ${endY}`;
      positionedEdges.push({
        edge,
        path,
        labelX: (startX + endX) / 2,
        labelY: arcY - 2,
        isRollback: true,
      });
    } else {
      const startX = src.x + src.width;
      const startY = src.y + src.height / 2 + parallelOffset;
      const endX = dst.x;
      const endY = dst.y + dst.height / 2 + parallelOffset;
      const midX = (startX + endX) / 2;
      const path =
        Math.abs(startY - endY) < 1
          ? `M ${startX} ${startY} L ${endX} ${endY}`
          : `M ${startX} ${startY} C ${midX} ${startY}, ${midX} ${endY}, ${endX} ${endY}`;
      positionedEdges.push({
        edge,
        path,
        labelX: midX,
        labelY: (startY + endY) / 2 - 5 + (parallelOffset > 0 ? 12 : 0),
        isRollback: false,
      });
    }
  }

  return {
    width: totalWidth,
    height: totalHeight,
    nodes: positionedNodes,
    edges: positionedEdges,
  };
}
