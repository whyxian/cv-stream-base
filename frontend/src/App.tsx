import clsx from "clsx";
import {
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
  StreamConfigWorkspace,
  StreamLogCard,
  StreamWall,
  VoiceControlButton,
} from "./components";
import { Tooltip } from "./components/Tooltip";
import { RuleStateGraphPanel } from "./components/workflow/RuleStateGraphPanel";
import { useI18n } from "./i18n";
import { fetchStreamsMeta } from "./sdk/api";
import { useBizLogStore } from "./stores/useBizLogStore";
import { useRuleStateStore } from "./stores/useRuleStateStore";
import { useStreamStore } from "./stores/useStreamStore";
import type { StreamsMeta } from "./types";

type AppNavView = "monitor" | "services" | "cameras" | "rules";
type DemoMode = "control-room" | "workstation-cards";

export function App() {
  const { locale, setLocale, t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);
  const activeStreamId = useStreamStore((s) => s.activeStreamId);
  const error = useStreamStore((s) => s.error);
  const setApiBaseUrl = useStreamStore((s) => s.setApiBaseUrl);
  const setActiveStreamId = useStreamStore((s) => s.setActiveStreamId);
  const refreshStreams = useStreamStore((s) => s.refreshStreams);

  const connectBizLogs = useBizLogStore((s) => s.connect);
  const disconnectBizLogs = useBizLogStore((s) => s.disconnect);

  // 左侧战术导航栏当前激活视图：实时监控大屏 / 推理服务池 / 摄像头接入 / 跨摄像头联动
  const [activeView, setActiveView] = useState<AppNavView>("monitor");
  const [focusStreamId, setFocusStreamId] = useState<string | null>(null);
  const [focusServiceId, setFocusServiceId] = useState<string | null>(null);
  const [demoMode, setDemoMode] = useState<DemoMode>("control-room");
  const [cardStreams, setCardStreams] = useState<Array<string | null>>([]);
  const [meta, setMeta] = useState<StreamsMeta | null>(null);

  // 后端地址弹出面板状态与即时连接反馈
  const storeToken = useStreamStore((s) => s.apiToken);
  const setStoreApiToken = useStreamStore((s) => s.setApiToken);
  const [serverPopoverOpen, setServerPopoverOpen] = useState(false);
  const [urlInput, setUrlInput] = useState(apiBaseUrl);
  const [tokenInput, setTokenInput] = useState(storeToken);
  const [connecting, setConnecting] = useState(false);
  const [connectFeedback, setConnectFeedback] = useState<{
    type: "ok" | "err";
    text: string;
  } | null>(null);
  const serverPopoverRef = useRef<HTMLDivElement | null>(null);
  const popoverTimerRef = useRef<number | null>(null);
  const refreshTimerRef = useRef<number | null>(null);
  const mountedBaseRef = useRef<string | null>(null);
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false);
  const [pendingViewSwitch, setPendingViewSwitch] = useState<{
    nextView: AppNavView;
    beforeSwitch?: () => void;
  } | null>(null);

  // 手动刷新按钮的旋转与完成打勾反馈
  const [refreshing, setRefreshing] = useState(false);
  const [refreshDone, setRefreshDone] = useState(false);

  useEffect(() => {
    return () => {
      if (popoverTimerRef.current !== null) window.clearTimeout(popoverTimerRef.current);
      if (refreshTimerRef.current !== null) window.clearTimeout(refreshTimerRef.current);
    };
  }, []);

  const refreshMeta = useCallback(async () => {
    try {
      const m = await fetchStreamsMeta(apiBaseUrl);
      setMeta(m);
      useRuleStateStore.getState().setMeta(m);
    } catch {
      // 忽略元信息加载错误，主监控视图不受影响
    }
  }, [apiBaseUrl]);

  // 全局数据生命周期管理：
  // 1) 首帧立即拉取流列表并建立全局唯一业务日志 SSE 连接（切换 apiBaseUrl 时由 setApiBaseUrl 触发刷新，避免重复请求）
  // 2) 每 3 秒轮询刷新各路 FPS / 运行状态；切换 apiBaseUrl 或卸载时清理定时器并断开 SSE
  useEffect(() => {
    if (mountedBaseRef.current === null) {
      void refreshStreams();
    }
    mountedBaseRef.current = apiBaseUrl;
    connectBizLogs(apiBaseUrl);
    const timer = window.setInterval(() => {
      if (document.hidden || useStreamStore.getState().loading) return;
      void refreshStreams();
    }, 3000);
    return () => {
      window.clearInterval(timer);
      disconnectBizLogs();
    };
  }, [apiBaseUrl, refreshStreams, connectBizLogs, disconnectBizLogs]);

  // 挂载、切换后端地址或切换语言时拉取本地化元信息 Schema（推理驱动、单/跨流规则文案）
  useEffect(() => {
    void locale;
    void refreshMeta();
  }, [locale, refreshMeta]);

  // 首次拿到后端流列表时初始化“工位卡片”默认绑定，并在流被删除时自动清理无效 stream_id
  useEffect(() => {
    const validIds = new Set(streams.map((s) => s.stream_id));
    setCardStreams((prev) => {
      if (prev.length === 0) {
        return streams.length > 0 ? streams.map((s) => s.stream_id) : prev;
      }
      let changed = false;
      const next = prev.map((id) => {
        if (id !== null && !validIds.has(id)) {
          changed = true;
          return null;
        }
        return id;
      });
      return changed ? next : prev;
    });
  }, [streams]);

  // 点击弹出层外部或按 Esc 自动收起后端服务地址弹框
  useEffect(() => {
    if (!serverPopoverOpen) return;
    const onMouseDown = (e: MouseEvent) => {
      if (serverPopoverRef.current && !serverPopoverRef.current.contains(e.target as Node)) {
        setServerPopoverOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setServerPopoverOpen(false);
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [serverPopoverOpen]);

  // 提交后端地址与可选 API Token，并立即探测 /api/health，给出明确的成功/失败反馈
  const handleSaveApiUrl = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = urlInput.trim().replace(/\/+$/, "");
    const cleanToken = tokenInput.trim();
    setConnecting(true);
    setConnectFeedback(null);
    try {
      const headers: Record<string, string> = {};
      if (cleanToken) {
        headers["X-API-Key"] = cleanToken;
      }
      const res = await fetch(`${cleaned}/api/auth/verify`, { headers });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const data = (await res.json()) as { version?: string };
      const sameUrl = cleaned === apiBaseUrl;
      setStoreApiToken(cleanToken);
      setApiBaseUrl(cleaned);
      if (sameUrl) {
        connectBizLogs(cleaned);
        void refreshStreams();
        void refreshMeta();
      }
      setConnectFeedback({
        type: "ok",
        text: t("ui.app.connected_ok", { version: data.version ?? "ok" }),
      });
      if (popoverTimerRef.current !== null) window.clearTimeout(popoverTimerRef.current);
      popoverTimerRef.current = window.setTimeout(() => {
        setServerPopoverOpen(false);
        popoverTimerRef.current = null;
      }, 900);
    } catch (err) {
      setConnectFeedback({
        type: "err",
        text: t("ui.app.connect_failed", {
          error: err instanceof Error ? err.message : String(err),
        }),
      });
    } finally {
      setConnecting(false);
    }
  };

  // 手动触发一次全量流状态与元信息刷新，并提供旋转 + 短暂打勾的视觉反馈
  const handleManualRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    setRefreshDone(false);
    try {
      await Promise.all([refreshStreams(), refreshMeta()]);
      setRefreshDone(true);
      if (refreshTimerRef.current !== null) window.clearTimeout(refreshTimerRef.current);
      refreshTimerRef.current = window.setTimeout(() => {
        setRefreshDone(false);
        refreshTimerRef.current = null;
      }, 1200);
    } finally {
      setRefreshing(false);
    }
  };

  const switchView = (nextView: AppNavView, beforeSwitch?: () => void) => {
    if (nextView !== activeView && hasUnsavedChanges) {
      setPendingViewSwitch({ nextView, beforeSwitch });
      return;
    }
    setHasUnsavedChanges(false);
    beforeSwitch?.();
    setActiveView(nextView);
  };

  const serverDisplayLabel = apiBaseUrl
    ? apiBaseUrl.replace(/^https?:\/\//, "")
    : t("ui.app.same_origin_api");

  const runningCount = streams.filter((s) => s.state === "RUNNING").length;
  const serviceCount = meta?.inference_services.length ?? 0;

  const activeViewTag =
    activeView === "monitor"
      ? t("ui.nav.monitor_tag")
      : activeView === "services"
        ? t("ui.nav.services_tag")
        : activeView === "cameras"
          ? t("ui.nav.cameras_tag")
          : t("ui.nav.rules_tag");

  const navItems: Array<{
    id: AppNavView;
    label: string;
    icon: typeof Monitor;
    dividerBefore?: boolean;
  }> = [
    { id: "monitor", label: t("ui.nav.monitor"), icon: Monitor },
    { id: "services", label: t("ui.nav.services"), icon: Cpu, dividerBefore: true },
    { id: "cameras", label: t("ui.nav.cameras"), icon: Cctv },
    { id: "rules", label: t("ui.nav.rules"), icon: GitMerge },
  ];

  return (
    <div className="flex h-screen flex-col bg-[#141619] text-white">
      {/* 顶部导航栏（Palantir nav-bar-dark 规范：#1e2124 + 1px 细线底边） */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#aaaaaa]/25 bg-[#1e2124] px-4 py-2">
        <div className="flex items-center gap-3">
          {/* 品牌几何标识：森林绿 #2b5945 圆点 + 精密线框 */}
          <div className="flex h-7 w-7 items-center justify-center rounded-[2px] border border-[#aaaaaa]/35 bg-[#141619]">
            <span className="h-2.5 w-2.5 rounded-full bg-[#2b5945] ring-1 ring-[#3d8b68]" />
          </div>
          <div className="flex items-baseline gap-2.5">
            <h1 className="text-sm font-semibold tracking-[-0.01em] text-white">CV STREAM BASE</h1>
            <span className="plt-mono text-[10px] tracking-[0.08em] text-[#767676] uppercase">
              {activeViewTag}
            </span>
          </div>
        </div>

        {/* 中央上下文控件：监控大屏显示布局切换，配置工作区显示实时运行态势摘要 */}
        {activeView === "monitor" ? (
          <div className="flex items-center rounded-[4px] border border-[#aaaaaa]/25 bg-[#141619] p-0.5">
            <button
              type="button"
              onClick={() => setDemoMode("control-room")}
              className={clsx(
                "inline-flex items-center gap-1.5 rounded-[3px] px-3 py-1 text-xs font-medium transition-colors",
                demoMode === "control-room"
                  ? "bg-white text-[#1e2124]"
                  : "text-[#aaaaaa] hover:text-white",
              )}
            >
              <LayoutGrid className="h-3.5 w-3.5" />
              {t("ui.app.mode_control_room")}
            </button>
            <button
              type="button"
              onClick={() => setDemoMode("workstation-cards")}
              className={clsx(
                "inline-flex items-center gap-1.5 rounded-[3px] px-3 py-1 text-xs font-medium transition-colors",
                demoMode === "workstation-cards"
                  ? "bg-white text-[#1e2124]"
                  : "text-[#aaaaaa] hover:text-white",
              )}
            >
              <Columns2 className="h-3.5 w-3.5" />
              {t("ui.app.mode_workstation_cards")}
            </button>
          </div>
        ) : (
          <div className="plt-mono inline-flex items-center gap-2 rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-1 text-[11px] text-[#aaaaaa]">
            <span
              className={clsx(
                "h-1.5 w-1.5 rounded-full",
                runningCount > 0 ? "bg-[#3d8b68]" : "bg-[#767676]",
              )}
            />
            {t("ui.app.status_summary", {
              running: runningCount,
              total: streams.length,
              services: serviceCount,
            })}
          </div>
        )}

        {/* 右侧工具区：后端连接弹出入口、手动刷新与语言切换 */}
        <div className="flex items-center gap-2">
          {/* 后端服务地址弹出触发按钮 + 悬浮输入/连接面板 */}
          <div ref={serverPopoverRef} className="relative inline-flex items-center">
            <button
              type="button"
              onClick={() => {
                setUrlInput(apiBaseUrl);
                setTokenInput(storeToken);
                setConnectFeedback(null);
                setServerPopoverOpen((v) => !v);
              }}
              className={clsx(
                "plt-mono inline-flex h-7 items-center gap-1.5 rounded-[4px] border px-2.5 text-xs transition-colors",
                serverPopoverOpen
                  ? "border-white bg-white/10 text-white"
                  : "border-[#aaaaaa]/30 bg-[#141619] text-[#aaaaaa] hover:border-white hover:text-white",
              )}
            >
              <span
                className={clsx(
                  "h-1.5 w-1.5 rounded-full",
                  error ? "bg-[#ff4136]" : "bg-[#3d8b68]",
                )}
              />
              <Server className="h-3.5 w-3.5" />
              <span className="max-w-[140px] truncate">{serverDisplayLabel}</span>
            </button>

            {serverPopoverOpen && (
              <form
                onSubmit={(e) => void handleSaveApiUrl(e)}
                className="absolute right-0 top-full z-40 mt-2 w-80 rounded-[2px] border border-[#aaaaaa]/40 bg-[#1e2124] p-3 shadow-[0_4px_12px_rgba(0,0,0,0.5)]"
              >
                <div className="mb-1 text-xs font-semibold text-white">
                  {t("ui.app.server_popover_title")}
                </div>
                <p className="mb-2.5 text-[11px] leading-relaxed text-[#767676]">
                  {t("ui.app.server_popover_hint")}
                </p>
                <div className="flex items-center gap-1.5">
                  <input
                    autoFocus
                    value={urlInput}
                    onChange={(e) => setUrlInput(e.target.value)}
                    placeholder={t("ui.app.api_placeholder")}
                    className="plt-mono min-w-0 flex-1 rounded-[4px] border border-[#aaaaaa]/35 bg-[#141619] px-2.5 py-1.5 text-xs text-white placeholder:text-[#767676] outline-none focus:border-white"
                  />
                  <button
                    type="submit"
                    disabled={connecting}
                    className="inline-flex shrink-0 items-center gap-1 rounded-[4px] bg-white px-3 py-1.5 text-xs font-semibold text-[#1e2124] transition-colors hover:bg-[#e6e6e6] disabled:opacity-60"
                  >
                    {connecting && <Loader2 className="h-3 w-3 animate-spin" />}
                    {connecting ? t("ui.app.connecting") : t("ui.app.connect")}
                  </button>
                </div>
                <div className="mt-2">
                  <label
                    htmlFor="api-token-input"
                    className="mb-1 block text-[11px] text-[#aaaaaa]"
                  >
                    {t("ui.app.api_token_label")}
                  </label>
                  <input
                    id="api-token-input"
                    type="password"
                    value={tokenInput}
                    onChange={(e) => setTokenInput(e.target.value)}
                    placeholder={t("ui.app.api_token_placeholder")}
                    className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/35 bg-[#141619] px-2.5 py-1.5 text-xs text-white placeholder:text-[#767676] outline-none focus:border-white"
                  />
                </div>
                {connectFeedback && (
                  <div
                    className={clsx(
                      "plt-mono mt-2 rounded-[2px] border px-2 py-1 text-[11px]",
                      connectFeedback.type === "ok"
                        ? "border-[#2b5945] bg-[#2b5945]/25 text-[#9ad9bc]"
                        : "border-[#ff4136]/50 bg-[#ff4136]/15 text-[#ff857e]",
                    )}
                  >
                    {connectFeedback.text}
                  </div>
                )}
              </form>
            )}
          </div>

          <VoiceControlButton />

          <Tooltip label={t("ui.app.refresh_streams")}>
            <button
              type="button"
              aria-label={t("ui.app.refresh_streams")}
              disabled={refreshing}
              onClick={() => void handleManualRefresh()}
              className={clsx(
                "inline-flex h-7 w-7 items-center justify-center rounded-[4px] border transition-colors",
                refreshDone
                  ? "border-[#3d8b68] bg-[#2b5945]/25 text-[#3d8b68]"
                  : "border-[#aaaaaa]/30 text-[#aaaaaa] hover:border-white hover:text-white",
              )}
            >
              {refreshDone ? (
                <Check className="h-3.5 w-3.5" />
              ) : (
                <RefreshCw className={clsx("h-3.5 w-3.5", refreshing && "animate-spin")} />
              )}
            </button>
          </Tooltip>

          {/* Palantir 紧凑战术语言切换器（中 / EN） */}
          <Tooltip label={t("ui.app.switch_language")}>
            <div className="plt-mono inline-flex h-7 items-center rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => setLocale("zh-CN")}
                className={clsx(
                  "inline-flex h-full items-center rounded-[2px] px-1.5 font-medium transition-colors",
                  locale === "zh-CN"
                    ? "bg-[#2b5945] text-white"
                    : "text-[#aaaaaa] hover:text-white",
                )}
              >
                中
              </button>
              <button
                type="button"
                onClick={() => setLocale("en-US")}
                className={clsx(
                  "inline-flex h-full items-center rounded-[2px] px-1.5 font-medium transition-colors",
                  locale === "en-US"
                    ? "bg-[#2b5945] text-white"
                    : "text-[#aaaaaa] hover:text-white",
                )}
              >
                EN
              </button>
            </div>
          </Tooltip>
        </div>
      </header>

      {error && (
        <div className="border-b border-[#ff4136]/50 bg-[#ff4136]/15 px-5 py-1.5 text-xs text-[#ff857e]">
          <span className="plt-mono mr-2 font-semibold text-[#ff4136]">[CONNECTION_ERR]</span>
          {t("ui.app.connection_error", {
            base: apiBaseUrl || t("ui.app.same_origin_api"),
            error,
          })}
        </div>
      )}

      {/* 主体框架：左侧 52px 战术导航 Rail + 右侧全页多视图工作区 */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        <nav
          aria-label={t("ui.nav.primary_nav")}
          className="flex w-[52px] shrink-0 flex-col items-center gap-1.5 border-r border-[#aaaaaa]/25 bg-[#1e2124] py-3"
        >
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = activeView === item.id;
            return (
              <div key={item.id} className="flex w-full flex-col items-center">
                {item.dividerBefore && <div className="my-1.5 w-6 border-t border-[#aaaaaa]/20" />}
                <Tooltip label={item.label} placement="right">
                  <button
                    type="button"
                    aria-label={item.label}
                    aria-current={active ? "page" : undefined}
                    onClick={() =>
                      switchView(item.id, () => {
                        setFocusStreamId(null);
                        setFocusServiceId(null);
                      })
                    }
                    className={clsx(
                      "relative flex h-9 w-9 items-center justify-center rounded-[3px] border transition-colors",
                      active
                        ? "border-white/40 bg-[#141619] text-white"
                        : "border-transparent text-[#aaaaaa] hover:border-[#aaaaaa]/25 hover:bg-white/5 hover:text-white",
                    )}
                  >
                    {active && (
                      <span className="absolute -left-[7px] top-1.5 bottom-1.5 w-[2px] rounded-r bg-[#3d8b68]" />
                    )}
                    <Icon className="h-4 w-4" />
                  </button>
                </Tooltip>
              </div>
            );
          })}
        </nav>

        {/* 右侧主画布：监控大屏保留 p-3 网格边距，三类配置工作区全屏无缝贴合零割裂 */}
        <main
          className={clsx(
            "flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden",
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
                      setCardStreams((prev) => {
                        const copy = prev.length > 0 ? [...prev] : [null, null];
                        copy[idx] = nextId;
                        return copy;
                      })
                    }
                  />
                ))}
              </div>
            ))}

          {activeView === "services" && (
            <div className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-[#1e2124]">
              <div className="border-b border-[#aaaaaa]/25 px-6 py-3">
                <div className="flex items-center gap-2.5">
                  <span className="plt-mono text-[11px] text-[#767676]">/01</span>
                  <Cpu className="h-4 w-4 text-[#aaaaaa]" />
                  <h2 className="text-sm font-semibold text-white">{t("ui.nav.services")}</h2>
                  <span className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                    {t("ui.nav.services_tag")}
                  </span>
                </div>
                <p className="mt-0.5 text-[11px] text-[#767676]">{t("ui.nav.services_desc")}</p>
              </div>
              <InferenceServicesEditor
                driverMetas={meta?.inference_drivers ?? []}
                singleRuleMetas={meta?.single_rules ?? []}
                initialServiceId={focusServiceId}
                onJumpToCamera={(streamId) =>
                  switchView("cameras", () => setFocusStreamId(streamId))
                }
                onSaved={() => {
                  void refreshMeta();
                  void refreshStreams();
                }}
                onDirtyChange={setHasUnsavedChanges}
              />
            </div>
          )}

          {activeView === "cameras" && (
            <StreamConfigWorkspace
              meta={meta}
              initialStreamId={focusStreamId}
              onJumpToService={(serviceId) =>
                switchView("services", () => setFocusServiceId(serviceId))
              }
              onDirtyChange={setHasUnsavedChanges}
            />
          )}

          {activeView === "rules" && (
            <div className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-[#1e2124]">
              <div className="border-b border-[#aaaaaa]/25 px-6 py-3">
                <div className="flex items-center gap-2.5">
                  <span className="plt-mono text-[11px] text-[#767676]">/03</span>
                  <GitMerge className="h-4 w-4 text-[#aaaaaa]" />
                  <h2 className="text-sm font-semibold text-white">{t("ui.nav.rules")}</h2>
                  <span className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                    {t("ui.nav.rules_tag")}
                  </span>
                </div>
                <p className="mt-0.5 text-[11px] text-[#767676]">{t("ui.nav.rules_desc")}</p>
              </div>
              <MultiRulesEditor
                multiRuleMetas={meta?.multi_rules ?? []}
                onJumpToCamera={(streamId) =>
                  switchView("cameras", () => setFocusStreamId(streamId))
                }
                onDirtyChange={setHasUnsavedChanges}
              />
            </div>
          )}
        </main>
      </div>

      <ConfirmDialog
        open={pendingViewSwitch !== null}
        title={t("ui.common.confirm")}
        message={t("ui.app.confirm_unsaved_switch")}
        variant="danger"
        onCancel={() => setPendingViewSwitch(null)}
        onConfirm={() => {
          if (!pendingViewSwitch) return;
          const { nextView, beforeSwitch } = pendingViewSwitch;
          setPendingViewSwitch(null);
          setHasUnsavedChanges(false);
          beforeSwitch?.();
          setActiveView(nextView);
        }}
      />
    </div>
  );
}
