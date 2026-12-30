import clsx from "clsx";
import { Volume1, Volume2, VolumeX } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useI18n } from "../i18n";
import { useRuleStateStore } from "../stores/useRuleStateStore";
import {
  makeMultiRuleVoiceKey,
  makeSingleRuleVoiceKey,
  useVoiceStore,
} from "../stores/useVoiceStore";
import type { ActiveRuleSummary, StreamsMeta } from "../types";
import { Tooltip } from "./Tooltip";

export interface StreamVoicePopoverProps {
  streamId: string;
  activeRules?: ActiveRuleSummary[];
}

interface VoiceRuleItem {
  key: string;
  label: string;
  scope: "single" | "multi";
  backendVoiceEnabled: boolean;
  participants?: string[];
}

type VoiceTriState = "global-off" | "no-rules" | "all-on" | "partial" | "all-muted";

const POPOVER_WIDTH = 280;
const VIEWPORT_PADDING = 8;
const TRIGGER_GAP = 6;

function buildStreamVoiceRules(
  streamId: string,
  activeRules: ActiveRuleSummary[] | undefined,
  ruleMeta: StreamsMeta | null,
): VoiceRuleItem[] {
  const items: VoiceRuleItem[] = [];
  const singleLabelByRule = new Map<string, string>();
  for (const spec of ruleMeta?.single_rules ?? []) {
    singleLabelByRule.set(spec.name, spec.label || spec.name);
  }
  const multiLabelByRule = new Map<string, string>();
  for (const spec of ruleMeta?.multi_rules ?? []) {
    multiLabelByRule.set(spec.name, spec.label || spec.name);
  }

  for (const r of activeRules ?? []) {
    items.push({
      key: makeSingleRuleVoiceKey(streamId, r.rule),
      label: singleLabelByRule.get(r.rule) ?? r.rule,
      scope: "single",
      backendVoiceEnabled: r.voice_enabled,
    });
  }

  for (const mr of ruleMeta?.active_multi_rules ?? []) {
    if (!mr.enabled || !mr.stream_ids.includes(streamId)) continue;
    const rawVoice = mr.params?.voice_enabled;
    items.push({
      key: makeMultiRuleVoiceKey(mr.rule_id),
      label: mr.name || multiLabelByRule.get(mr.rule) || mr.rule,
      scope: "multi",
      backendVoiceEnabled: rawVoice !== false,
      participants: mr.stream_ids,
    });
  }

  return items;
}

function computeVoiceTriState(
  globalVoiceEnabled: boolean,
  rules: VoiceRuleItem[],
  mutedRuleKeys: string[],
): { state: VoiceTriState; mutedCount: number; controllableKeys: string[] } {
  const controllableKeys = rules.filter((r) => r.backendVoiceEnabled).map((r) => r.key);
  const mutedCount = controllableKeys.filter((k) => mutedRuleKeys.includes(k)).length;

  if (!globalVoiceEnabled) {
    return { state: "global-off", mutedCount, controllableKeys };
  }
  if (controllableKeys.length === 0) {
    return { state: "no-rules", mutedCount: 0, controllableKeys };
  }
  if (mutedCount === 0) {
    return { state: "all-on", mutedCount, controllableKeys };
  }
  if (mutedCount < controllableKeys.length) {
    return { state: "partial", mutedCount, controllableKeys };
  }
  return { state: "all-muted", mutedCount, controllableKeys };
}

function renderTriStateIcon(state: VoiceTriState) {
  if (state === "all-on") return <Volume2 className="h-3.5 w-3.5" />;
  if (state === "partial") return <Volume1 className="h-3.5 w-3.5" />;
  return <VolumeX className="h-3.5 w-3.5" />;
}

function getTriggerTone(state: VoiceTriState): string {
  if (state === "all-on") return "text-[#9ad9bc] hover:bg-white/10 hover:text-white";
  if (state === "partial" || state === "all-muted") {
    return "bg-[#d4a017]/15 text-[#d4a017] hover:bg-[#d4a017]/25";
  }
  return "text-[#767676] hover:bg-white/10 hover:text-white";
}

function VoiceRuleRow({
  item,
  muted,
  onToggle,
}: {
  item: VoiceRuleItem;
  muted: boolean;
  onToggle: (ruleKey: string) => void;
}) {
  const { t } = useI18n();
  const disabled = !item.backendVoiceEnabled;

  return (
    <button
      type="button"
      disabled={disabled}
      onClick={() => onToggle(item.key)}
      className={clsx(
        "flex w-full items-center justify-between gap-2 rounded-xs border px-2.5 py-2 text-left transition-colors",
        disabled
          ? "cursor-not-allowed border-[#aaaaaa]/15 bg-[#141619]/60 opacity-60"
          : muted
            ? "border-[#d4a017]/35 bg-[#d4a017]/10 hover:bg-[#d4a017]/15"
            : "border-[#aaaaaa]/20 bg-[#141619] hover:border-[#aaaaaa]/45 hover:bg-white/5",
      )}
    >
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5">
          <span
            className={clsx(
              "shrink-0 rounded-[2px] border px-1 py-px text-[9px] font-medium leading-tight",
              item.scope === "multi"
                ? "border-[#3d8b68]/50 bg-[#2b5945]/25 text-[#9ad9bc]"
                : "border-[#aaaaaa]/25 bg-white/5 text-[#aaaaaa]",
            )}
          >
            {item.scope === "multi"
              ? t("ui.player.voice_multi_badge")
              : t("ui.player.voice_single_badge")}
          </span>
          <span className="truncate text-[11px] font-medium text-white">{item.label}</span>
        </div>
        {item.scope === "multi" && item.participants && item.participants.length > 0 && (
          <div className="plt-mono mt-0.5 truncate text-[10px] text-[#888888]">
            {item.participants.join(" · ")}
          </div>
        )}
      </div>

      {disabled ? (
        <span className="shrink-0 text-[10px] text-[#767676]">
          {t("ui.player.voice_rule_backend_off")}
        </span>
      ) : muted ? (
        <VolumeX className="h-3.5 w-3.5 shrink-0 text-[#d4a017]" />
      ) : (
        <Volume2 className="h-3.5 w-3.5 shrink-0 text-[#9ad9bc]" />
      )}
    </button>
  );
}

/**
 * 播放器工具栏按后处理规则粒度的语音静音弹出面板（Portal 挂载防小格子裁切）：
 * 1) 独立控制当前摄像头挂载的单流规则与跨摄像头联合规则静音状态；
 * 2) 跨流联合规则静音状态在所有参与摄像头间实时联动；
 * 3) 触发图标呈三态：全开（Volume2）/ 部分关闭（Volume1）/ 全部静音或全局关闭（VolumeX）。
 */
export function StreamVoicePopover({ streamId, activeRules }: StreamVoicePopoverProps) {
  const { t } = useI18n();
  const ruleMeta = useRuleStateStore((s) => s.meta);
  const globalVoiceEnabled = useVoiceStore((s) => s.enabled);
  const mutedRuleKeys = useVoiceStore((s) => s.mutedRuleKeys);
  const toggleRuleMuted = useVoiceStore((s) => s.toggleRuleMuted);
  const setRulesMuted = useVoiceStore((s) => s.setRulesMuted);

  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState<{ left: number; top: number } | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  const rules = useMemo(
    () => buildStreamVoiceRules(streamId, activeRules, ruleMeta),
    [streamId, activeRules, ruleMeta],
  );
  const { state, mutedCount, controllableKeys } = useMemo(
    () => computeVoiceTriState(globalVoiceEnabled, rules, mutedRuleKeys),
    [globalVoiceEnabled, rules, mutedRuleKeys],
  );

  const totalCount = controllableKeys.length;
  const allMuted = totalCount > 0 && mutedCount === totalCount;

  const tooltipText = useMemo(() => {
    if (state === "global-off") return t("ui.player.voice_global_off");
    if (state === "no-rules") return t("ui.player.voice_no_rules");
    if (state === "all-on") return t("ui.player.voice_all_on");
    if (state === "partial") {
      return t("ui.player.voice_partial", { muted: mutedCount, total: totalCount });
    }
    return t("ui.player.voice_all_muted");
  }, [state, mutedCount, totalCount, t]);

  useEffect(() => {
    if (!open) return;
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) {
        return;
      }
      setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    const onResize = () => setOpen(false);
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onResize);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onResize);
    };
  }, [open]);

  useLayoutEffect(() => {
    const ruleCount = rules.length;
    void ruleCount;
    if (!open || !triggerRef.current || !popoverRef.current) return;
    const tr = triggerRef.current.getBoundingClientRect();
    const pr = popoverRef.current.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    const fitsBelow = tr.bottom + TRIGGER_GAP + pr.height <= vh - VIEWPORT_PADDING;
    const top = fitsBelow ? tr.bottom + TRIGGER_GAP : tr.top - pr.height - TRIGGER_GAP;
    const left = tr.right - pr.width;

    setCoords({
      left: Math.max(VIEWPORT_PADDING, Math.min(left, vw - pr.width - VIEWPORT_PADDING)),
      top: Math.max(VIEWPORT_PADDING, Math.min(top, vh - pr.height - VIEWPORT_PADDING)),
    });
  }, [open, rules.length]);

  const popoverStyle = coords
    ? { position: "fixed" as const, left: coords.left, top: coords.top, zIndex: 9990 }
    : {
        position: "fixed" as const,
        left: -9999,
        top: -9999,
        zIndex: 9990,
        visibility: "hidden" as const,
      };

  return (
    <>
      <Tooltip label={tooltipText}>
        <button
          ref={triggerRef}
          type="button"
          aria-label={tooltipText}
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className={clsx(
            "rounded-[3px] p-1 transition-colors",
            open ? "bg-white/15 text-white" : getTriggerTone(state),
          )}
        >
          {renderTriStateIcon(state)}
        </button>
      </Tooltip>

      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            ref={popoverRef}
            style={{ ...popoverStyle, width: POPOVER_WIDTH }}
            onClick={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
            className="plt-pop-in rounded-xs border border-[#aaaaaa]/40 bg-[#1e2124] p-3 text-xs shadow-[0_6px_18px_rgba(0,0,0,0.6)]"
          >
            <div className="mb-2 flex items-center justify-between gap-2 border-b border-[#aaaaaa]/20 pb-2">
              <span className="font-semibold text-white">{t("ui.player.voice_popover_title")}</span>
              {totalCount > 0 && (
                <button
                  type="button"
                  onClick={() => setRulesMuted(controllableKeys, !allMuted)}
                  className="shrink-0 rounded-xs border border-[#aaaaaa]/30 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#cccccc] transition-colors hover:border-white hover:text-white"
                >
                  {allMuted ? t("ui.player.voice_unmute_all") : t("ui.player.voice_mute_all")}
                </button>
              )}
            </div>

            {!globalVoiceEnabled && (
              <div className="mb-2 rounded-xs border border-[#d4a017]/35 bg-[#d4a017]/10 px-2 py-1.5 text-[11px] text-[#d4a017]">
                {t("ui.player.voice_global_off_banner")}
              </div>
            )}

            {rules.length === 0 ? (
              <div className="py-4 text-center text-[11px] text-[#767676]">
                {t("ui.player.voice_no_rules")}
              </div>
            ) : (
              <div className="max-h-60 space-y-1.5 overflow-y-auto pr-0.5">
                {rules.map((item) => (
                  <VoiceRuleRow
                    key={item.key}
                    item={item}
                    muted={mutedRuleKeys.includes(item.key)}
                    onToggle={toggleRuleMuted}
                  />
                ))}
              </div>
            )}
          </div>,
          document.body,
        )}
    </>
  );
}
