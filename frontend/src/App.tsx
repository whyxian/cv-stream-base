import { useEffect, useState } from "react";
import { Columns2, LayoutGrid, RefreshCw, Server, Settings2 } from "lucide-react";
import clsx from "clsx";
import { BizLogPanel, StreamLogCard, StreamManagerModal, StreamWall } from "./components";
import { useI18n } from "./i18n";
import { useBizLogStore } from "./stores/useBizLogStore";
import { useStreamStore } from "./stores/useStreamStore";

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

  const [demoMode, setDemoMode] = useState<DemoMode>("control-room");
  const [configOpen, setConfigOpen] = useState(false);
  const [urlInput, setUrlInput] = useState(apiBaseUrl);
  const [cardStreams, setCardStreams] = useState<Array<string | null>>([]);

  // 全局数据生命周期管理：
  // 1) 首帧立即拉取流列表并建立全局唯一业务日志 SSE 连接
  // 2) 每 3 秒轮询刷新各路 FPS / 运行状态；切换 apiBaseUrl 或卸载时清理定时器并断开 SSE
  useEffect(() => {
    void refreshStreams();
    connectBizLogs(apiBaseUrl);
    const timer = window.setInterval(() => {
      void refreshStreams();
    }, 3000);
    return () => {
      window.clearInterval(timer);
      disconnectBizLogs();
    };
  }, [apiBaseUrl, refreshStreams, connectBizLogs, disconnectBizLogs]);

  // 仅在首次拿到后端流列表时初始化“工位卡片”默认绑定，后续保留用户手动切换的选择
  useEffect(() => {
    if (streams.length === 0) return;
    setCardStreams((prev) => (prev.length > 0 ? prev : streams.map((s) => s.stream_id)));
  }, [streams]);

  const handleSaveApiUrl = (e: React.FormEvent) => {
    e.preventDefault();
    setApiBaseUrl(urlInput);
  };

  return (
    <div className="flex h-screen flex-col bg-[#141619] text-white">
      {/* 顶部导航栏（Palantir nav-bar-dark 规范：#1e2124 + 1px 细线底边） */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#aaaaaa]/25 bg-[#1e2124] px-5 py-2.5">
        <div className="flex items-center gap-3">
          {/* 品牌几何标识：森林绿 #2b5945 圆点 + 精密线框 */}
          <div className="flex h-7 w-7 items-center justify-center rounded-[2px] border border-[#aaaaaa]/35 bg-[#141619]">
            <span className="h-2.5 w-2.5 rounded-full bg-[#2b5945] ring-1 ring-[#3d8b68]" />
          </div>
          <div className="flex items-baseline gap-2.5">
            <h1 className="text-sm font-semibold tracking-[-0.01em] text-white">
              CV STREAM BASE
            </h1>
            <span className="plt-mono text-[10px] tracking-[0.08em] text-[#767676] uppercase">
              {t("ui.app.subtitle")}
            </span>
          </div>
        </div>

        {/* 演示视图切换：展示如何用同一套通用组件拼出不同现场布局 */}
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

        {/* 后端服务地址快捷配置、摄像头配置与语言切换入口 */}
        <form onSubmit={handleSaveApiUrl} className="flex items-center gap-2">
          <div className="relative">
            <Server className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#767676]" />
            <input
              value={urlInput}
              onChange={(e) => setUrlInput(e.target.value)}
              placeholder={t("ui.app.api_placeholder")}
              className="plt-mono w-48 rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] py-1 pl-8 pr-2 text-xs text-white placeholder:text-[#767676] outline-none focus:border-white"
            />
          </div>
          <button
            type="submit"
            className="rounded-[4px] border border-[#aaaaaa]/40 bg-transparent px-2.5 py-1 text-xs font-medium text-white transition-colors hover:border-white hover:bg-white/10"
          >
            {t("ui.app.connect")}
          </button>
          <button
            type="button"
            onClick={() => setConfigOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-[4px] bg-white px-3 py-1 text-xs font-semibold text-[#1e2124] transition-colors hover:bg-[#e6e6e6]"
          >
            <Settings2 className="h-3.5 w-3.5" />
            {t("ui.app.camera_config")}
          </button>
          <button
            type="button"
            title={t("ui.app.refresh_streams")}
            onClick={() => void refreshStreams()}
            className="rounded-[4px] border border-[#aaaaaa]/30 p-1.5 text-[#aaaaaa] transition-colors hover:border-white hover:text-white"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
          {/* Palantir 紧凑战术语言切换器（中 / EN） */}
          <div
            title={t("ui.app.switch_language")}
            className="plt-mono flex items-center rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] p-0.5 text-[11px]"
          >
            <button
              type="button"
              onClick={() => setLocale("zh-CN")}
              className={clsx(
                "rounded-[2px] px-1.5 py-0.5 font-medium transition-colors",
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
                "rounded-[2px] px-1.5 py-0.5 font-medium transition-colors",
                locale === "en-US"
                  ? "bg-[#2b5945] text-white"
                  : "text-[#aaaaaa] hover:text-white",
              )}
            >
              EN
            </button>
          </div>
        </form>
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

      {/* 主工作区：两种布局共享同一套 Store 与通用组件（中控大屏 = 电视墙 + 跟随焦点日志；工位卡片 = 独立多流卡片） */}
      <main className="min-h-0 flex-1 overflow-hidden p-3">
        {demoMode === "control-room" ? (
          <div className="grid h-full min-h-0 grid-cols-1 gap-3 lg:grid-cols-12">
            <StreamWall
              defaultLayout="2x2"
              activeStreamId={activeStreamId}
              onActiveStreamChange={setActiveStreamId}
              className="lg:col-span-8"
            />
            <BizLogPanel
              mode="switchable"
              activeStreamId={activeStreamId}
              defaultFollowFocus
              className="lg:col-span-4"
            />
          </div>
        ) : (
          <div className="grid h-full grid-cols-1 gap-3 overflow-y-auto md:grid-cols-2">
            {(cardStreams.length > 0 ? cardStreams : [null, null]).map((sid, idx) => (
              <StreamLogCard
                key={idx}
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
        )}
      </main>

      {/* 全量视频流配置弹窗 */}
      <StreamManagerModal open={configOpen} onClose={() => setConfigOpen(false)} />
    </div>
  );
}
