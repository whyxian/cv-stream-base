import { create } from "zustand";
import type { RuleStateSnapshot, StreamsMeta } from "../types";

interface RuleStateStore {
  /** 按 state_key（scope:owner_id:rule_name）索引的全部活跃后处理状态机快照 */
  statesByKey: Record<string, RuleStateSnapshot>;
  /** 最新本地化的后端规则元信息（含各规则的 state_machine 拓扑定义） */
  meta: StreamsMeta | null;
  setMeta: (meta: StreamsMeta | null) => void;
  replaceAll: (snapshots: RuleStateSnapshot[]) => void;
  upsert: (snapshot: RuleStateSnapshot) => void;
  clear: () => void;
}

const isValidSnap = (s: RuleStateSnapshot): boolean =>
  Boolean(s && typeof s.state_key === "string" && s.state_key);

export const useRuleStateStore = create<RuleStateStore>((set) => ({
  statesByKey: {},
  meta: null,
  setMeta: (meta) => set({ meta }),

  replaceAll: (snapshots) => {
    const next: Record<string, RuleStateSnapshot> = {};
    for (const snap of snapshots) {
      if (isValidSnap(snap)) next[snap.state_key] = snap;
    }
    set({ statesByKey: next });
  },

  upsert: (snapshot) => {
    if (!isValidSnap(snapshot)) return;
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
      return { statesByKey: { ...state.statesByKey, [snapshot.state_key]: snapshot } };
    });
  },

  clear: () => set({ statesByKey: {} }),
}));
