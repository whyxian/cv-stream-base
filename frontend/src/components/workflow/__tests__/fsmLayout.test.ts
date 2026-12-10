import { describe, expect, it } from "vitest";
import type { StateMachineSpec } from "../../../types";
import { computeFsmLayout } from "../fsmLayout";

describe("computeFsmLayout", () => {
  it("lays out a 5-step linear SOP in a single horizontal row", () => {
    const spec: StateMachineSpec = {
      is_linear: true,
      nodes: [
        { id: "A", label: "备料", label_key: "api.fsm.step_a", kind: "start", camera_hint: null },
        { id: "B", label: "定位", label_key: "api.fsm.step_b", kind: "normal", camera_hint: null },
        { id: "C", label: "装配", label_key: "api.fsm.step_c", kind: "normal", camera_hint: null },
        { id: "D", label: "复检", label_key: "api.fsm.step_d", kind: "normal", camera_hint: null },
        { id: "E", label: "放行", label_key: "api.fsm.step_e", kind: "end", camera_hint: null },
      ],
      transitions: [
        { from_id: "A", to_id: "B", label: null, label_key: null, kind: "forward" },
        { from_id: "B", to_id: "C", label: null, label_key: null, kind: "forward" },
        { from_id: "C", to_id: "D", label: null, label_key: null, kind: "forward" },
        { from_id: "D", to_id: "E", label: null, label_key: null, kind: "forward" },
      ],
    };

    const layout = computeFsmLayout(spec);
    expect(layout.nodes).toHaveLength(5);
    expect(layout.edges).toHaveLength(4);
    expect(layout.width).toBeGreaterThan(400);
    // 所有节点在同一行且 x 严格递增
    const y0 = layout.nodes[0].y;
    for (let i = 0; i < layout.nodes.length; i += 1) {
      expect(layout.nodes[i].y).toBe(y0);
      if (i > 0) {
        expect(layout.nodes[i].x).toBeGreaterThan(layout.nodes[i - 1].x);
      }
    }
  });

  it("layers branching DAG nodes and curves rollback edges without NaN", () => {
    const spec: StateMachineSpec = {
      is_linear: false,
      nodes: [
        { id: "A", label: "开始", label_key: "k.a", kind: "start", camera_hint: "CAM-01" },
        { id: "B1", label: "支路1", label_key: "k.b1", kind: "normal", camera_hint: "CAM-01" },
        { id: "B2", label: "支路2", label_key: "k.b2", kind: "normal", camera_hint: "CAM-02" },
        { id: "C", label: "结束", label_key: "k.c", kind: "end", camera_hint: "CAM-02" },
      ],
      transitions: [
        { from_id: "A", to_id: "B1", label: "正常", label_key: null, kind: "branch" },
        { from_id: "A", to_id: "B2", label: "复检", label_key: null, kind: "branch" },
        { from_id: "B1", to_id: "C", label: null, label_key: null, kind: "forward" },
        { from_id: "B2", to_id: "A", label: "退回", label_key: null, kind: "rollback" },
      ],
    };

    const layout = computeFsmLayout(spec);
    const b1 = layout.nodes.find((n) => n.node.id === "B1");
    const b2 = layout.nodes.find((n) => n.node.id === "B2");
    expect(b1).toBeDefined();
    expect(b2).toBeDefined();
    // 同一列两条支路纵向分开，无重叠
    expect(b1?.col).toBe(b2?.col);
    expect(b1?.y).not.toBe(b2?.y);
    const rollbackEdge = layout.edges.find((e) => e.isRollback);
    expect(rollbackEdge?.path).toContain("C ");
  });
});
