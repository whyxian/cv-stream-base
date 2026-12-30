import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BizLogEntry } from "../../types";
import type { VoiceAnnouncer } from "../../voice";
import { useStreamStore } from "../useStreamStore";
import {
  _setVoiceAnnouncerForTest,
  makeMultiRuleVoiceKey,
  makeSingleRuleVoiceKey,
  resolveEntryStreamIds,
  resolveEntryVoiceRuleKey,
  useVoiceStore,
} from "../useVoiceStore";

function makeEntry(overrides: Partial<BizLogEntry> = {}): BizLogEntry {
  return {
    id: overrides.id ?? "log-1",
    ts: overrides.ts ?? "2026-12-30T00:00:00Z",
    level: overrides.level ?? "WARNING",
    stream_id: overrides.stream_id === undefined ? "cam_01" : overrides.stream_id,
    stream_name: overrides.stream_name ?? "CAM 01",
    message: overrides.message ?? "Alert triggered",
    error_code: null,
    hint: null,
    repeat_count: 1,
    voice: overrides.voice === undefined ? { text: "测试告警" } : overrides.voice,
    rule_id: overrides.rule_id === undefined ? "consecutive_alert" : overrides.rule_id,
    rule_name: overrides.rule_name ?? "连续告警",
    rule_scope: overrides.rule_scope === undefined ? "single" : overrides.rule_scope,
    related_stream_ids: overrides.related_stream_ids ?? [],
  };
}

describe("useVoiceStore rule-level mute and 3-tier scope", () => {
  const enqueue = vi.fn();
  const stopRuleKey = vi.fn();
  const stopAll = vi.fn();

  beforeEach(() => {
    enqueue.mockClear();
    stopRuleKey.mockClear();
    stopAll.mockClear();
    _setVoiceAnnouncerForTest({
      detectPreferredProviderId: () => "beep-fallback",
      enqueue,
      stopRuleKey,
      stopAll,
      stopStream: vi.fn(),
    } as unknown as VoiceAnnouncer);

    useVoiceStore.setState({
      enabled: true,
      volume: 0.9,
      rate: 1.0,
      scope: "all",
      mutedRuleKeys: [],
      visibleStreamIds: [],
      speakingText: null,
    });
    useStreamStore.setState({ activeStreamId: null });
  });

  afterEach(() => {
    _setVoiceAnnouncerForTest(null);
  });

  it("resolves rule keys and merged stream ids for single, multi, and system entries", () => {
    const single = makeEntry({
      stream_id: "cam_01",
      rule_id: "consecutive_alert",
      rule_scope: "single",
    });
    expect(resolveEntryVoiceRuleKey(single)).toBe("single:cam_01:consecutive_alert");
    expect(resolveEntryStreamIds(single)).toEqual(["cam_01"]);

    const multi = makeEntry({
      stream_id: "cam_02",
      rule_id: "station_a_dual_fsm",
      rule_scope: "multi",
      related_stream_ids: ["cam_01", "cam_02"],
    });
    expect(resolveEntryVoiceRuleKey(multi)).toBe("multi:station_a_dual_fsm");
    expect(resolveEntryStreamIds(multi)).toEqual(["cam_01", "cam_02"]);

    const sys = makeEntry({
      stream_id: null,
      rule_id: null,
      rule_scope: null,
      related_stream_ids: [],
    });
    expect(resolveEntryVoiceRuleKey(sys)).toBeNull();
    expect(resolveEntryStreamIds(sys)).toEqual([]);
  });

  it("mutes single-stream rules independently without affecting other rules or cameras", () => {
    const cam1RuleA = makeSingleRuleVoiceKey("cam_01", "consecutive_alert");
    useVoiceStore.getState().toggleRuleMuted(cam1RuleA);
    expect(stopRuleKey).toHaveBeenCalledWith(cam1RuleA);

    useVoiceStore
      .getState()
      .handleIncomingLog(makeEntry({ stream_id: "cam_01", rule_id: "consecutive_alert" }));
    expect(enqueue).not.toHaveBeenCalled();

    useVoiceStore
      .getState()
      .handleIncomingLog(makeEntry({ stream_id: "cam_01", rule_id: "action_sequence" }));
    useVoiceStore
      .getState()
      .handleIncomingLog(makeEntry({ stream_id: "cam_02", rule_id: "consecutive_alert" }));
    expect(enqueue).toHaveBeenCalledTimes(2);
  });

  it("shares mute state for multi-camera rules across all participating cameras", () => {
    const multiKey = makeMultiRuleVoiceKey("station_a_dual_fsm");
    useVoiceStore.getState().toggleRuleMuted(multiKey);

    useVoiceStore.getState().handleIncomingLog(
      makeEntry({
        stream_id: "cam_01",
        rule_id: "station_a_dual_fsm",
        rule_scope: "multi",
        related_stream_ids: ["cam_01", "cam_02"],
      }),
    );
    useVoiceStore.getState().handleIncomingLog(
      makeEntry({
        stream_id: "cam_02",
        rule_id: "station_a_dual_fsm",
        rule_scope: "multi",
        related_stream_ids: ["cam_01", "cam_02"],
      }),
    );
    expect(enqueue).not.toHaveBeenCalled();

    // 同路单流规则仍正常播报
    useVoiceStore
      .getState()
      .handleIncomingLog(
        makeEntry({ stream_id: "cam_02", rule_id: "consecutive_alert", rule_scope: "single" }),
      );
    expect(enqueue).toHaveBeenCalledTimes(1);
    expect(enqueue.mock.calls[0][2]).toMatchObject({
      ruleKey: "single:cam_02:consecutive_alert",
    });
  });

  it("filters by 3-tier scope: all / visible / focus (including multi-cam related_stream_ids)", () => {
    const multiEntry = makeEntry({
      stream_id: "cam_02",
      rule_id: "relay_rule",
      rule_scope: "multi",
      related_stream_ids: ["cam_01", "cam_02"],
    });
    const sysEntry = makeEntry({
      stream_id: null,
      rule_id: null,
      rule_scope: null,
      related_stream_ids: [],
    });

    // all: 全部放行
    useVoiceStore.setState({ scope: "all", visibleStreamIds: [] });
    useVoiceStore.getState().handleIncomingLog(makeEntry({ stream_id: "cam_09" }));
    expect(enqueue).toHaveBeenCalledTimes(1);

    // visible: 仅上墙画面放行（跨流只要任一关联路上墙即放行，系统级始终放行）
    enqueue.mockClear();
    useVoiceStore.setState({ scope: "visible", visibleStreamIds: ["cam_01", "cam_03"] });
    useVoiceStore.getState().handleIncomingLog(makeEntry({ stream_id: "cam_04" }));
    expect(enqueue).not.toHaveBeenCalled();
    useVoiceStore.getState().handleIncomingLog(multiEntry);
    useVoiceStore.getState().handleIncomingLog(sysEntry);
    expect(enqueue).toHaveBeenCalledTimes(2);

    // focus: 仅焦点画面放行（跨流需焦点位于 related_stream_ids 内，系统级始终放行）
    enqueue.mockClear();
    useVoiceStore.setState({ scope: "focus" });
    useStreamStore.setState({ activeStreamId: "cam_03" });
    useVoiceStore.getState().handleIncomingLog(multiEntry);
    expect(enqueue).not.toHaveBeenCalled();
    useStreamStore.setState({ activeStreamId: "cam_01" });
    useVoiceStore.getState().handleIncomingLog(multiEntry);
    useVoiceStore.getState().handleIncomingLog(sysEntry);
    expect(enqueue).toHaveBeenCalledTimes(2);
  });

  it("supports batch setRulesMuted for mute-all and unmute-all", () => {
    const keys = [
      makeSingleRuleVoiceKey("cam_01", "consecutive_alert"),
      makeMultiRuleVoiceKey("station_a_dual_fsm"),
    ];
    useVoiceStore.getState().setRulesMuted(keys, true);
    expect(useVoiceStore.getState().mutedRuleKeys).toEqual(keys);
    expect(stopRuleKey).toHaveBeenCalledTimes(2);

    useVoiceStore.getState().setRulesMuted([keys[0]], false);
    expect(useVoiceStore.getState().mutedRuleKeys).toEqual([keys[1]]);
  });
});
