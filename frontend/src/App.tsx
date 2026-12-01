import { useEffect, useState } from "react";
import { Activity, Columns2, LayoutGrid, RefreshCw, Server, Settings2 } from "lucide-react";
import clsx from "clsx";
import { BizLogPanel, StreamLogCard, StreamManagerModal, StreamWall } from "./components";
import { useBizLogStore } from "./stores/useBizLogStore";
import { useStreamStore } from "./stores/useStreamStore";

type DemoMode = "control-room" | "workstation-cards";

export function App() {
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

  // 定时轮询流状态，并维护全局唯一的业务日志 SSE 实时连接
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

  // 根据后端返回的流列表初始化“工位独立卡片”模式的默认绑定
  useEffect(() => {
    if (streams.length === 0) return;
    setCardStreams((prev) => (prev.length > 0 ? prev : streams.map((s) => s.stream_id)));
  }, [streams]);

  const handleSaveApiUrl = (e: React.FormEvent) => {
    e.preventDefault();
    setApiBaseUrl(urlInput);
  };

  return (
    <div className="flex h-screen flex-col bg-slate-950 text-slate-100">
      {/* 顶部导航栏 */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-900/90 px-4 py-2.5">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
            <Activity className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-sm font-bold tracking-tight text-slate-100">
              CV Stream Base · 视觉流基座
            </h1>
            <p className="text-[11px] text-slate-400">
              通用 WebRTC 监控组件 + 三层日志实时联动演示
            </p>
          </div>
        </div>

        {/* 演示视图切换：展示如何用同一套通用组件拼出不同现场布局 */}
        <div className="flex items-center gap-1 rounded-lg bg-slate-950 p-1">
          <button
            type="button"
            onClick={() => setDemoMode("control-room")}
            className={clsx(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors",
              demoMode === "control-room"
                ? "bg-sky-600 text-white"
                : "text-slate-400 hover:bg-slate-800 hover:text-slate-100",
            )}
          >
            <LayoutGrid className="h-3.5 w-3.5" />
            中控大屏（视频墙 + 联动日志）
          </button>
          <button
            type="button"
            onClick={() => setDemoMode("workstation-cards")}
            className={clsx(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors",
              demoMode === "workstation-cards"
                ? "bg-sky-600 text-white"
                : "text-slate-400 hover:bg-slate-800 hover:text-slate-100",
            )}
          >
            <Columns2 className="h-3.5 w-3.5" />
            工位独立卡片（每路自带日志）
          </button>
        </div>

        {/* 后端服务地址快捷配置 */}
        <form onSubmit={handleSaveApiUrl} className="flex items-center gap-1.5">
          <div className="relative">
            <Server className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              value={urlInput}
              onChange={(e) => setUrlInput(e.target.value)}
              placeholder="http://127.0.0.1:8000"
              className="w-48 rounded-lg border border-slate-700 bg-slate-950 py-1 pl-7 pr-2 font-mono text-xs text-slate-200 outline-none focus:border-sky-500"
            />
          </div>
          <button
            type="submit"
            className="rounded-lg bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700"
          >
            连接
          </button>
          <button
            type="button"
            onClick={() => setConfigOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-xs font-medium text-sky-300 hover:bg-sky-500/25"
          >
            <Settings2 className="h-3.5 w-3.5" />
            摄像头配置
          </button>
          <button
            type="button"
            title="刷新流列表"
            onClick={() => void refreshStreams()}
            className="rounded-lg border border-slate-800 p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
        </form>
      </header>

      {error && (
        <div className="border-b border-rose-500/30 bg-rose-950/50 px-4 py-1.5 text-xs text-rose-200">
          后端服务连接异常（{apiBaseUrl}）：{error} — 请确认 `cv-stream-server` 已启动。
        </div>
      )}

      {/* 主工作区 */}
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
