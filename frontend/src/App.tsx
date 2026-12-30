import clsx from "clsx";
import {
  BarChart3,
  Cctv,
  Check,
  Columns2,
  Cpu,
  GitMerge,
  LayoutGrid,
  Loader2,
  Monitor,
  RefreshCw,
  Server,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  BizLogPanel,
  ConfirmDialog,
  InferenceServicesEditor,
  MultiRulesEditor,
  SegmentedTabs,
  StatsWorkspace,
  StreamConfigWorkspace,
  StreamLogCard,
  StreamWall,
  VoiceControlButton,
} from "./components";
import { Tooltip } from "./components/Tooltip";
import { RuleStateGraphPanel } from "./components/workflow/RuleStateGraphPanel";
import { useI18n } from "./i18n";
import { fetchStreamsMeta, verifyAuth } from "./sdk/api";
import { useBizLogStore } from "./stores/useBizLogStore";
import { useRuleStateStore } from "./stores/useRuleStateStore";
import { useStreamStore } from "./stores/useStreamStore";
import { useVoiceStore } from "./stores/useVoiceStore";
import type { StreamsMeta } from "./types";

type AppNavView = "monitor" | "stats" | "services" | "cameras" | "rules";
type DemoMode = "control-room" | "workstation-cards";

const TAG_KEYS = {
  monitor: "ui.nav.monitor_tag",
  stats: "ui.nav.stats_tag",
  services: "ui.nav.services_tag",
  cameras: "ui.nav.cameras_tag",
  rules: "ui.nav.rules_tag",
} as const;

const INPUT_CLS =
  "plt-mono rounded-sm border border-(--plt-hairline-strong) bg-(--plt-floor) px-2.5 py-1.5 text-xs text-white placeholder:text-(--plt-graphite) outline-none focus:border-white";

function ServerPopover({
  apiBaseUrl,
  storeToken,
  error,
  onConnected,
}: {
  apiBaseUrl: string;
  storeToken: string;
  error: string | null;
  onConnected: (url: string, token: string) => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [urlInput, setUrlInput] = useState(apiBaseUrl);
  const [tokenInput, setTokenInput] = useState(storeToken);
  const [connecting, setConnecting] = useState(false);
  const [fb, setFb] = useState<{ type: "ok" | "err"; text: string } | null>(null);
  const ref = useRef<HTMLDivElement | null>(null);
  const timerRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    },
    [],
  );

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = urlInput.trim().replace(/\/+$/, "");
    const cleanToken = tokenInput.trim();
    setConnecting(true);
    setFb(null);
    try {
      const data = await verifyAuth(cleaned, cleanToken);
      onConnected(cleaned, cleanToken);
      setFb({
        type: "ok",
        text: t("ui.app.connected_ok", { version: (data as { version?: string }).version ?? "ok" }),
      });
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => {
        setOpen(false);
        timerRef.current = null;
      }, 900);
    } catch (err) {
      setFb({
        type: "err",
        text: t("ui.app.connect_failed", {
          error: err instanceof Error ? err.message : String(err),
        }),
      });
    } finally {
      setConnecting(false);
    }
  };

  return (
    <div ref={ref} className="relative inline-flex items-center">
      <button
        type="button"
        onClick={() => {
          setUrlInput(apiBaseUrl);
          setTokenInput(storeToken);
          setFb(null);
          setOpen((v) => !v);
        }}
        className={clsx(
          "plt-mono inline-flex h-7 items-center gap-1.5 rounded-sm border px-2.5 text-xs transition-colors",
          open
            ? "border-white bg-white/10 text-white"
            : "border-(--plt-hairline-strong) bg-(--plt-floor) text-(--plt-silver) hover:border-white hover:text-white",
        )}
      >
        <span
          className={clsx(
            "h-1.5 w-1.5 rounded-full",
            error ? "bg-(--plt-error)" : "bg-(--plt-accent-bright)",
          )}
        />
        <Server className="h-3.5 w-3.5" />
        <span className="max-w-[140px] truncate">
          {apiBaseUrl ? apiBaseUrl.replace(/^https?:\/\//, "") : t("ui.app.same_origin_api")}
        </span>
      </button>

      {open && (
        <form
          onSubmit={(e) => void handleSubmit(e)}
          className="plt-pop-in absolute right-0 top-full z-40 mt-2 w-80 rounded-xs border border-(--plt-hairline-strong) bg-(--plt-surface) p-3 shadow-[0_4px_12px_rgba(0,0,0,0.5)]"
        >
          <div className="mb-1 text-xs font-semibold text-white">
            {t("ui.app.server_popover_title")}
          </div>
          <p className="mb-2.5 text-[11px] leading-relaxed text-(--plt-graphite)">
            {t("ui.app.server_popover_hint")}
          </p>
          <div className="flex items-center gap-1.5">
            <input
              autoFocus
              value={urlInput}
              onChange={(e) => setUrlInput(e.target.value)}
              placeholder={t("ui.app.api_placeholder")}
              className={clsx("min-w-0 flex-1", INPUT_CLS)}
            />
            <button
              type="submit"
              disabled={connecting}
              className="inline-flex shrink-0 items-center gap-1 rounded-sm bg-white px-3 py-1.5 text-xs font-semibold text-(--plt-surface) hover:bg-[#e6e6e6] disabled:opacity-60"
            >
              {connecting && <Loader2 className="h-3 w-3 animate-spin" />}
              {connecting ? t("ui.app.connecting") : t("ui.app.connect")}
            </button>
          </div>
          <div className="mt-2">
            <label htmlFor="api-token-input" className="mb-1 block text-[11px] text-(--plt-silver)">
              {t("ui.app.api_token_label")}
            </label>
            <input
              id="api-token-input"
              type="password"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder={t("ui.app.api_token_placeholder")}
              className={clsx("w-full", INPUT_CLS)}
            />
          </div>
          {fb && (
            <div
              className={clsx(
                "plt-mono mt-2 rounded-xs border px-2 py-1 text-[11px]",
                fb.type === "ok"
                  ? "border-(--plt-accent) bg-(--plt-accent)/25 text-[#9ad9bc]"
                  : "border-(--plt-error)/50 bg-(--plt-error)/15 text-[#ff857e]",
              )}
            >
              {fb.text}
            </div>
          )}
        </form>
      )}
    </div>
  );
}

export function App() {
  const { locale, setLocale, t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const storeToken = useStreamStore((s) => s.apiToken);
  const streams = useStreamStore((s) => s.streams);
  const activeStreamId = useStreamStore((s) => s.activeStreamId);
  const error = useStreamStore((s) => s.error);
  const setApiBaseUrl = useStreamStore((s) => s.setApiBaseUrl);
  const setStoreApiToken = useStreamStore((s) => s.setApiToken);
  const setActiveStreamId = useStreamStore((s) => s.setActiveStreamId);
  const refreshStreams = useStreamStore((s) => s.refreshStreams);
  const voiceEnabled = useVoiceStore((s) => s.enabled);
  const autoplayBlocked = useVoiceStore((s) => s.autoplayBlocked);
  const unlockAudio = useVoiceStore((s) => s.unlockAudio);
  const connectBizLogs = useBizLogStore((s) => s.connect);
  const disconnectBizLogs = useBizLogStore((s) => s.disconnect);

  const [activeView, setActiveView] = useState<AppNavView>("monitor");
  const [focusStreamId, setFocusStreamId] = useState<string | null>(null);
  const [focusServiceId, setFocusServiceId] = useState<string | null>(null);
  const [demoMode, setDemoMode] = useState<DemoMode>("control-room");
  const [cardStreams, setCardStreams] = useState<Array<string | null>>([]);
  const [meta, setMeta] = useState<StreamsMeta | null>(null);
  const [dirty, setDirty] = useState(false);
  const [pendingSwitch, setPendingSwitch] = useState<{ next: AppNavView; fn?: () => void } | null>(
    null,
  );
  const [refreshState, setRefreshState] = useState<"idle" | "busy" | "done">("idle");
  const refreshTimerRef = useRef<number | null>(null);
  const mountedRef = useRef<string | null>(null);

  useEffect(
    () => () => {
      if (refreshTimerRef.current !== null) window.clearTimeout(refreshTimerRef.current);
    },
    [],
  );

  const refreshMeta = useCallback(async () => {
    try {
      const m = await fetchStreamsMeta(apiBaseUrl);
      setMeta(m);
      useRuleStateStore.getState().setMeta(m);
    } catch {
      /* ignore */
    }
  }, [apiBaseUrl]);

  useEffect(() => {
    if (mountedRef.current === null) void refreshStreams();
    mountedRef.current = apiBaseUrl;
    connectBizLogs(apiBaseUrl);
    const tm = window.setInterval(() => {
      if (!document.hidden && !useStreamStore.getState().loading) {
        void refreshStreams({ silent: true });
      }
    }, 3000);
    return () => {
      window.clearInterval(tm);
      disconnectBizLogs();
    };
  }, [apiBaseUrl, refreshStreams, connectBizLogs, disconnectBizLogs]);

  useEffect(() => {
    void locale;
    void refreshMeta();
  }, [locale, refreshMeta]);

  useEffect(() => {
    const valid = new Set(streams.map((s) => s.stream_id));
    setCardStreams((prev) => {
      if (prev.length === 0) return streams.length > 0 ? streams.map((s) => s.stream_id) : prev;
      const next = prev.map((id) => (id !== null && !valid.has(id) ? null : id));
      return next.some((id, i) => id !== prev[i]) ? next : prev;
    });
  }, [streams]);

  // 切到非监控视图或工位卡片模式时同步上墙流 ID（电视墙模式下由 StreamWall 自身维护）
  useEffect(() => {
    if (activeView !== "monitor") {
      useVoiceStore.getState().setVisibleStreamIds([]);
      return;
    }
    if (demoMode === "workstation-cards") {
      const ids = cardStreams.filter((id): id is string => Boolean(id));
      useVoiceStore.getState().setVisibleStreamIds(ids);
    }
  }, [activeView, demoMode, cardStreams]);

  const handleManualRefresh = async () => {
    if (refreshState === "busy") return;
    setRefreshState("busy");
    try {
      await Promise.all([refreshStreams(), refreshMeta()]);
      setRefreshState("done");
      if (refreshTimerRef.current !== null) window.clearTimeout(refreshTimerRef.current);
      refreshTimerRef.current = window.setTimeout(() => {
        setRefreshState("idle");
        refreshTimerRef.current = null;
      }, 1200);
    } catch {
      setRefreshState("idle");
    }
  };

  const switchView = (next: AppNavView, fn?: () => void) => {
    if (next !== activeView && dirty) return setPendingSwitch({ next, fn });
    setDirty(false);
    fn?.();
    setActiveView(next);
  };

  const runningCount = streams.filter((s) => s.state === "RUNNING").length;
  const navItems: Array<{
    id: AppNavView;
    label: string;
    icon: typeof Monitor;
    divider?: boolean;
  }> = [
    { id: "monitor", label: t("ui.nav.monitor"), icon: Monitor },
    { id: "stats", label: t("ui.nav.stats"), icon: BarChart3 },
    { id: "services", label: t("ui.nav.services"), icon: Cpu, divider: true },
    { id: "cameras", label: t("ui.nav.cameras"), icon: Cctv },
    { id: "rules", label: t("ui.nav.rules"), icon: GitMerge },
  ];

  return (
    <div className="flex h-screen flex-col bg-(--plt-floor) text-white">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-(--plt-hairline) bg-(--plt-surface) px-4 py-2">
        <div className="flex items-center gap-3">
          <div className="flex h-7 w-7 items-center justify-center rounded-xs border border-(--plt-hairline-strong) bg-(--plt-floor)">
            <span className="h-2.5 w-2.5 rounded-full bg-(--plt-accent) ring-1 ring-(--plt-accent-bright)" />
          </div>
          <div className="flex items-baseline gap-2.5">
            <h1 className="text-sm font-semibold tracking-[-0.01em] text-white">CV STREAM BASE</h1>
            <span className="plt-mono text-[10px] tracking-[0.08em] text-(--plt-graphite) uppercase">
              {t(TAG_KEYS[activeView])}
            </span>
          </div>
        </div>

        {activeView === "monitor" ? (
          <SegmentedTabs
            value={demoMode}
            measureKey={locale}
            onChange={setDemoMode}
            buttonClassName="px-3 py-1 text-xs"
            items={[
              {
                id: "control-room",
                icon: <LayoutGrid className="h-3.5 w-3.5" />,
                label: t("ui.app.mode_control_room"),
              },
              {
                id: "workstation-cards",
                icon: <Columns2 className="h-3.5 w-3.5" />,
                label: t("ui.app.mode_workstation_cards"),
              },
            ]}
          />
        ) : (
          <div className="plt-mono inline-flex items-center gap-2 rounded-xs border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1 text-[11px] text-(--plt-silver)">
            <span
              className={clsx(
                "h-1.5 w-1.5 rounded-full",
                runningCount > 0 ? "bg-(--plt-accent-bright)" : "bg-(--plt-graphite)",
              )}
            />
            {t("ui.app.status_summary", {
              running: runningCount,
              total: streams.length,
              services: meta?.inference_services.length ?? 0,
            })}
          </div>
        )}

        <div className="flex items-center gap-2">
          <ServerPopover
            apiBaseUrl={apiBaseUrl}
            storeToken={storeToken}
            error={error}
            onConnected={(cleaned, cleanToken) => {
              const same = cleaned === apiBaseUrl;
              setStoreApiToken(cleanToken);
              setApiBaseUrl(cleaned);
              if (same) {
                connectBizLogs(cleaned);
                void refreshStreams();
                void refreshMeta();
              }
            }}
          />
          <VoiceControlButton />
          <Tooltip label={t("ui.app.refresh_streams")}>
            <button
              type="button"
              aria-label={t("ui.app.refresh_streams")}
              disabled={refreshState === "busy"}
              onClick={() => void handleManualRefresh()}
              className={clsx(
                "inline-flex h-7 w-7 items-center justify-center rounded-sm border transition-colors",
                refreshState === "done"
                  ? "border-(--plt-accent-bright) bg-(--plt-accent)/25 text-(--plt-accent-bright)"
                  : "border-(--plt-hairline-strong) text-(--plt-silver) hover:border-white hover:text-white",
              )}
            >
              {refreshState === "done" ? (
                <Check className="h-3.5 w-3.5" />
              ) : (
                <RefreshCw
                  className={clsx("h-3.5 w-3.5", refreshState === "busy" && "animate-spin")}
                />
              )}
            </button>
          </Tooltip>
          <Tooltip label={t("ui.app.switch_language")}>
            <SegmentedTabs
              value={locale}
              onChange={setLocale}
              className="plt-mono h-7 border-(--plt-hairline-strong) text-[11px]"
              indicatorClassName="rounded-xs bg-(--plt-accent)"
              buttonClassName="h-full rounded-xs px-1.5 text-[11px]"
              activeTextClassName="text-white"
              items={[
                { id: "zh-CN", label: "中" },
                { id: "en-US", label: "EN" },
              ]}
            />
          </Tooltip>
        </div>
      </header>

      {error && (
        <div className="border-b border-(--plt-error)/50 bg-(--plt-error)/15 px-5 py-1.5 text-xs text-[#ff857e]">
          <span className="plt-mono mr-2 font-semibold text-(--plt-error)">[CONNECTION_ERR]</span>
          {t("ui.app.connection_error", { base: apiBaseUrl || t("ui.app.same_origin_api"), error })}
        </div>
      )}

      {voiceEnabled && autoplayBlocked && (
        <div className="flex items-center justify-between gap-3 border-b border-[#d4a017]/50 bg-[#d4a017]/15 px-5 py-1.5 text-xs text-[#f3cf68]">
          <span>
            <span className="plt-mono mr-2 font-semibold text-[#d4a017]">[AUDIO_BLOCKED]</span>
            {t("ui.voice.autoplay_blocked_banner")}
          </span>
          <button
            type="button"
            onClick={unlockAudio}
            className="shrink-0 rounded-xs border border-[#d4a017]/60 bg-[#d4a017]/20 px-2.5 py-0.5 text-[11px] font-medium text-white transition-colors hover:bg-[#d4a017]/35"
          >
            {t("ui.voice.autoplay_unlock_btn")}
          </button>
        </div>
      )}

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <nav
          aria-label={t("ui.nav.primary_nav")}
          className="flex w-[52px] shrink-0 flex-col items-center gap-1.5 border-r border-(--plt-hairline) bg-(--plt-surface) py-3"
        >
          {navItems.map(({ id, label, icon: Icon, divider }) => {
            const active = activeView === id;
            return (
              <div key={id} className="flex w-full flex-col items-center">
                {divider && <div className="my-1.5 w-6 border-t border-(--plt-hairline)" />}
                <Tooltip label={label} placement="right">
                  <button
                    type="button"
                    aria-label={label}
                    aria-current={active ? "page" : undefined}
                    onClick={() =>
                      switchView(id, () => {
                        setFocusStreamId(null);
                        setFocusServiceId(null);
                      })
                    }
                    className={clsx(
                      "relative flex h-9 w-9 items-center justify-center rounded-[3px] border transition-colors",
                      active
                        ? "border-white/40 bg-(--plt-floor) text-white"
                        : "border-transparent text-(--plt-silver) hover:border-(--plt-hairline) hover:bg-white/5 hover:text-white",
                    )}
                  >
                    {active && (
                      <span className="absolute -left-[7px] top-1.5 bottom-1.5 w-[2px] rounded-r bg-(--plt-accent-bright)" />
                    )}
                    <Icon className="h-4 w-4" />
                  </button>
                </Tooltip>
              </div>
            );
          })}
        </nav>

        <main
          className={clsx(
            "flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto lg:overflow-hidden",
            activeView === "monitor" ? "p-3" : "p-0",
          )}
        >
          {activeView === "monitor" &&
            (demoMode === "control-room" ? (
              <div className="grid h-full min-h-0 grid-cols-1 gap-3 lg:grid-cols-12">
                <StreamWall
                  defaultLayout="2x2"
                  activeStreamId={activeStreamId}
                  onActiveStreamChange={setActiveStreamId}
                  className="lg:col-span-8"
                />
                <div className="flex min-h-0 flex-col gap-3 lg:col-span-4">
                  <RuleStateGraphPanel activeStreamId={activeStreamId} />
                  <BizLogPanel
                    mode="switchable"
                    activeStreamId={activeStreamId}
                    defaultFollowFocus
                    className="min-h-0 flex-1"
                  />
                </div>
              </div>
            ) : (
              <div className="grid h-full grid-cols-1 gap-3 overflow-y-auto md:grid-cols-2">
                {(cardStreams.length > 0 ? cardStreams : [null, null]).map((sid, idx) => (
                  <StreamLogCard
                    key={sid ?? `slot-${idx}`}
                    streamId={sid}
                    showSelector
                    onSelectStream={(nextId) =>
                      setCardStreams((p) => {
                        const c = p.length > 0 ? [...p] : [null, null];
                        c[idx] = nextId;
                        return c;
                      })
                    }
                  />
                ))}
              </div>
            ))}

          {activeView === "stats" && <StatsWorkspace />}

          {activeView === "services" && (
            <InferenceServicesEditor
              driverMetas={meta?.inference_drivers ?? []}
              singleRuleMetas={meta?.single_rules ?? []}
              initialServiceId={focusServiceId}
              onJumpToCamera={(id) => switchView("cameras", () => setFocusStreamId(id))}
              onSaved={() => {
                void refreshMeta();
                void refreshStreams();
              }}
              onDirtyChange={setDirty}
            />
          )}

          {activeView === "cameras" && (
            <StreamConfigWorkspace
              meta={meta}
              initialStreamId={focusStreamId}
              onJumpToService={(id) => switchView("services", () => setFocusServiceId(id))}
              onDirtyChange={setDirty}
            />
          )}

          {activeView === "rules" && (
            <MultiRulesEditor
              multiRuleMetas={meta?.multi_rules ?? []}
              onJumpToCamera={(id) => switchView("cameras", () => setFocusStreamId(id))}
              onDirtyChange={setDirty}
            />
          )}
        </main>
      </div>

      <ConfirmDialog
        open={pendingSwitch !== null}
        title={t("ui.common.confirm")}
        message={t("ui.app.confirm_unsaved_switch")}
        variant="danger"
        onCancel={() => setPendingSwitch(null)}
        onConfirm={() => {
          if (!pendingSwitch) return;
          const { next, fn } = pendingSwitch;
          setPendingSwitch(null);
          setDirty(false);
          fn?.();
          setActiveView(next);
        }}
      />
    </div>
  );
}
