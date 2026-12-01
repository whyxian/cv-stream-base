import { useMemo, useRef, type ReactNode } from "react";
import {
  Camera,
  Maximize2,
  RefreshCw,
  RotateCcw,
  Video,
  VideoOff,
} from "lucide-react";
import clsx from "clsx";
import { useWhepPlayer, type PlayerStatus } from "../sdk/useWhepPlayer";
import { useStreamStore } from "../stores/useStreamStore";

export interface StreamPlayerProps {
  /** 要播放的视频流 ID；传 null 或空值时展示未绑定占位态。 */
  streamId: string | null;
  /** 是否在顶部标题栏内置视频流切换下拉框。 */
  showSelector?: boolean;
  /** 用户通过内置下拉框切换视频流时的回调。 */
  onSelectStream?: (streamId: string | null) => void;
  /** 是否高亮边框（用于标记视频墙中当前选中的焦点画面）。 */
  isActive?: boolean;
  /** 单击播放器设为焦点时的回调。 */
  onFocus?: () => void;
  /** 双击播放器时的回调（例如在视频墙中放大/还原单格）。 */
  onDoubleClick?: () => void;
  /** 顶部工具栏右侧的自定义扩展操作插槽。 */
  headerExtra?: ReactNode;
  /** 画面叠加层插槽（用于放置业务告警角标、计数统计等自定义内容）。 */
  overlay?: ReactNode;
  compact?: boolean;
  className?: string;
}

const STATUS_BADGE: Record<PlayerStatus, { label: string; dot: string; text: string }> = {
  idle: { label: "空闲", dot: "bg-slate-400", text: "text-slate-300" },
  connecting: { label: "连接中", dot: "bg-amber-400 animate-pulse", text: "text-amber-300" },
  playing: { label: "实时推流", dot: "bg-emerald-400", text: "text-emerald-300" },
  reconnecting: { label: "重连中", dot: "bg-amber-500 animate-pulse", text: "text-amber-300" },
  offline: { label: "离线", dot: "bg-rose-500", text: "text-rose-300" },
};

/**
 * 通用单路 WebRTC 播放器积木组件。
 * 可独立使用、嵌入 StreamWall 多宫格视频墙，或与日志框组成 StreamLogCard。
 */
export function StreamPlayer({
  streamId,
  showSelector = false,
  onSelectStream,
  isActive = false,
  onFocus,
  onDoubleClick,
  headerExtra,
  overlay,
  compact = false,
  className,
}: StreamPlayerProps) {
  const streams = useStreamStore((s) => s.streams);
  const restartBackendStream = useStreamStore((s) => s.restart);

  const stream = useMemo(
    () => streams.find((item) => item.stream_id === streamId) ?? null,
    [streams, streamId],
  );

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const { status, errorText, reconnect, captureSnapshot } = useWhepPlayer(
    stream?.play_urls.webrtc_whep,
    videoRef,
  );

  const badge = STATUS_BADGE[status];

  const handleFullscreen = () => {
    const el = containerRef.current;
    if (!el) return;
    if (document.fullscreenElement) {
      void document.exitFullscreen();
    } else {
      void el.requestFullscreen();
    }
  };

  return (
    <div
      ref={containerRef}
      onClick={onFocus}
      onDoubleClick={onDoubleClick}
      className={clsx(
        "group relative flex flex-col overflow-hidden rounded-xl border bg-slate-900/90 transition-colors",
        isActive
          ? "border-sky-400/80 ring-2 ring-sky-500/25"
          : "border-slate-800 hover:border-slate-700",
        className,
      )}
    >
      {/* 顶部控制栏 */}
      <div
        className={clsx(
          "flex items-center justify-between gap-2 border-b border-slate-800/80 bg-slate-950/75 px-3",
          compact ? "py-1.5" : "py-2",
        )}
      >
        <div className="flex min-w-0 items-center gap-2">
          <Video className="h-4 w-4 shrink-0 text-sky-400" />
          {showSelector ? (
            <select
              value={streamId ?? ""}
              onClick={(e) => e.stopPropagation()}
              onChange={(e) => onSelectStream?.(e.target.value || null)}
              className="max-w-[190px] truncate rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-xs font-medium text-slate-100 outline-none focus:border-sky-500"
            >
              <option value="">-- 未绑定流 --</option>
              {streams.map((item) => (
                <option key={item.stream_id} value={item.stream_id}>
                  {item.name} ({item.stream_id})
                </option>
              ))}
            </select>
          ) : (
            <span className="truncate text-xs font-semibold text-slate-100">
              {stream ? stream.name : streamId || "未选择视频流"}
            </span>
          )}

          <span
            className={clsx(
              "inline-flex shrink-0 items-center gap-1.5 rounded-full bg-slate-800/90 px-2 py-0.5 text-[11px] font-medium",
              badge.text,
            )}
          >
            <span className={clsx("h-1.5 w-1.5 rounded-full", badge.dot)} />
            {badge.label}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1" onClick={(e) => e.stopPropagation()}>
          {stream && (
            <span className="hidden rounded bg-slate-800/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 sm:inline">
              {stream.out_fps.toFixed(1)} FPS · {stream.avg_algo_ms.toFixed(0)}ms
            </span>
          )}
          {headerExtra}
          <button
            type="button"
            title="本地截图"
            onClick={() =>
              captureSnapshot(`${streamId ?? "stream"}_${Date.now()}.png`)
            }
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <Camera className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            title="重连播放器"
            onClick={reconnect}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
          {stream && (
            <button
              type="button"
              title="重启后端拉流管线"
              onClick={() => void restartBackendStream(stream.stream_id)}
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-amber-300"
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>
          )}
          <button
            type="button"
            title="全屏"
            onClick={handleFullscreen}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <Maximize2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* 视频画面区域 */}
      <div className="relative flex flex-1 items-center justify-center bg-black min-h-[180px]">
        <video
          ref={videoRef}
          autoPlay
          muted
          playsInline
          className={clsx(
            "h-full w-full object-contain",
            status !== "playing" && "opacity-25",
          )}
        />

        {status !== "playing" && (
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center">
            <VideoOff className="h-8 w-8 text-slate-500" />
            <div className="text-xs font-medium text-slate-300">
              {!stream
                ? "请从左上角下拉框选择视频流"
                : status === "connecting"
                  ? "正在建立 WebRTC 低延迟连接..."
                  : "画面等待中 / 正在自动重连..."}
            </div>
            {errorText && (
              <div className="max-w-xs truncate rounded bg-slate-900/90 px-2 py-1 font-mono text-[10px] text-amber-300/90">
                {errorText}
              </div>
            )}
          </div>
        )}

        {/* 业务自定义浮层插槽 */}
        {overlay && <div className="pointer-events-none absolute inset-0">{overlay}</div>}
      </div>
    </div>
  );
}
