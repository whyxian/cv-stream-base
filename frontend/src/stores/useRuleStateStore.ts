import { create } from "zustand";
import type { RuleStateSnapshot, StreamsMeta } from "../types";

interface RuleStateStore {
  /** 按 state_key（scope:owner_id:rule_name）索引的全部活跃后处理状态机快照 */
  statesByKey: Record<string, RuleStateSnapshot>;
  /** 最新本地化的后端规则元信息（含各规则的 state_machine 拓扑定义） */
  meta: StreamsMeta | null;
  /** 更新后端元信息（切换语言或刷新元信息时同步） */
  setMeta: (meta: StreamsMeta | null) => void;
  /** 建连或规则热重载时全量替换活跃快照 */
  replaceAll: (snapshots: RuleStateSnapshot[]) => void;
  /** 收到增量 rule_state SSE 事件时原子更新单条状态机快照 */
  upsert: (snapshot: RuleStateSnapshot) => void;
  /** 切换后端服务地址或断开连接时清空旧状态 */
  clear: () => void;
}

export const useRuleStateStore = create<RuleStateStore>((set) => ({
  statesByKey: {},
  meta: null,

  setMeta: (meta) => {
    set({ meta });
  },

  replaceAll: (snapshots) => {
    const next: Record<string, RuleStateSnapshot> = {};
    for (const snap of snapshots) {
      if (snap && typeof snap.state_key === "string" && snap.state_key) {
        next[snap.state_key] = snap;
      }
    }
    set({ statesByKey: next });
  },

  upsert: (snapshot) => {
    if (!snapshot || typeof snapshot.state_key !== "string" || !snapshot.state_key) {
      return;
    }
    set((state) => {
      const existing = state.statesByKey[snapshot.state_key];
      if (
        existing &&
        typeof existing.updated_at === "number" &&
        typeof snapshot.updated_at === "number" &&
        snapshot.updated_at < existing.updated_at
      ) {
        return state;
      }
      return {
        statesByKey: {
          ...state.statesByKey,
          [snapshot.state_key]: snapshot,
        },
      };
    });
  },

  clear: () => {
    set({ statesByKey: {} });
  },
}));
