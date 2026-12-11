import clsx from "clsx";
import { Camera, Maximize2, RefreshCw, RotateCcw, VideoOff, Volume2, VolumeX } from "lucide-react";
import { type ReactNode, useMemo, useRef, useState } from "react";
import { useI18n } from "../i18n";
import { type PlayerStatus, useWhepPlayer } from "../sdk/useWhepPlayer";
import { useStreamStore } from "../stores/useStreamStore";
import { useVoiceStore } from "../stores/useVoiceStore";
import type { RuleStateSnapshot } from "../types";
import { ConfirmDialog } from "./ConfirmDialog";
import { Tooltip } from "./Tooltip";
import { RuleStateCompactBar } from "./workflow/RuleStateCompactBar";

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
  /** 点击底部状态机进度条展开按钮时的回调（可选）。 */
  onExpandRuleState?: (snapshot: RuleStateSnapshot) => void;
  compact?: boolean;
  className?: string;
}

// 将 useWhepPlayer 返回的连接状态机映射为状态圆点、文案与文字颜色
const STATUS_BADGE: Record<PlayerStatus, { label: string; dot: string; text: string }> = {
  idle: { label: "IDLE", dot: "bg-[#767676]", text: "text-[#767676]" },
  connecting: { label: "SYNCING", dot: "bg-[#d4a017] animate-pulse", text: "text-[#d4a017]" },
  playing: { label: "LIVE", dot: "bg-[#3d8b68]", text: "text-[#aaaaaa]" },
  reconnecting: { label: "RETRY", dot: "bg-[#d4a017] animate-pulse", text: "text-[#d4a017]" },
  offline: { label: "OFFLINE", dot: "bg-[#ff4136]", text: "text-[#ff4136]" },
};

/**
 * 通用单路 WebRTC 播放器积木组件（Palantir Gotham 暗色战术风）。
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
  onExpandRuleState,
  compact = false,
  className,
}: StreamPlayerProps) {
  const { t } = useI18n();
  const streams = useStreamStore((s) => s.streams);
  const restartBackendStream = useStreamStore((s) => s.restart);
  const globalVoiceEnabled = useVoiceStore((s) => s.enabled);
  const isStreamMuted = useVoiceStore((s) =>
    streamId ? s.mutedStreamIds.includes(streamId) : false,
  );
  const toggleStreamMuted = useVoiceStore((s) => s.toggleStreamMuted);
  const [confirmRestartOpen, setConfirmRestartOpen] = useState(false);

  // 1) 从全局流列表中解析当前 streamId 对应的运行态元数据，供拉流地址、FPS/耗时展示与后端重启使用
  const stream = useMemo(
    () => streams.find((item) => item.stream_id === streamId) ?? null,
    [streams, streamId],
  );

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  // 2) 挂载 WHEP WebRTC 播放器 Hook：自动管理信令协商、断线重连以及基于当前视频帧的本地截图
  const { status, errorText, reconnect, captureSnapshot } = useWhepPlayer(
    stream?.play_urls.webrtc_whep,
    videoRef,
  );

  const badge = STATUS_BADGE[status];

  // 3) 对整个播放器容器（而非仅 <video> 元素）申请全屏，确保顶部工具栏与自定义 overlay 在全屏下仍可见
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
        "group relative flex flex-col overflow-hidden rounded-[2px] border bg-[#1e2124] transition-colors",
        isActive ? "border-white/85" : "border-[#aaaaaa]/25 hover:border-[#aaaaaa]/55",
        className,
      )}
    >
      {/* 顶部控制栏 */}
      <div
        className={clsx(
          "flex items-center justify-between gap-2 border-b border-[#aaaaaa]/20 bg-[#1e2124] px-3",
          compact ? "py-1.5" : "py-2",
        )}
      >
        <div className="flex min-w-0 items-center gap-2">
          {/* Palantir 标志性分类圆点指示器 */}
          <span className={clsx("h-2 w-2 shrink-0 rounded-full", badge.dot)} />
          <span
            className={clsx(
              "plt-mono shrink-0 text-[10px] font-medium tracking-[0.08em]",
              badge.text,
            )}
          >
            {badge.label}
          </span>
          <span className="text-[#767676]">/</span>

          {showSelector ? (
            <select
              aria-label={t("ui.player.select_stream_prompt")}
              value={streamId ?? ""}
              // 阻止冒泡，避免点击下拉框切换流时误触发外层 onFocus / onDoubleClick
              onClick={(e) => e.stopPropagation()}
              onDoubleClick={(e) => e.stopPropagation()}
              onChange={(e) => onSelectStream?.(e.target.value || null)}
              className="max-w-[180px] truncate rounded-[3px] border border-[#aaaaaa]/25 bg-[#141619] px-1.5 py-0.5 text-xs font-medium text-white outline-none focus:border-white"
            >
              <option value="">{t("ui.player.unbound_option")}</option>
              {streams.map((item) => (
                <option key={item.stream_id} value={item.stream_id}>
                  {item.name} ({item.stream_id})
                </option>
              ))}
            </select>
          ) : (
            <span className="truncate text-xs font-medium text-white">
              {stream ? stream.name : streamId || t("ui.player.unselected")}
            </span>
          )}
        </div>

        {/* 工具栏按钮区同样阻止事件冒泡，避免误触发外层焦点切换或双击放大 */}
        <div
          className="flex shrink-0 items-center gap-1"
          onClick={(e) => e.stopPropagation()}
          onDoubleClick={(e) => e.stopPropagation()}
        >
          {stream && (
            <span className="plt-mono hidden border border-[#aaaaaa]/20 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa] sm:inline">
              {stream.out_fps.toFixed(1)} FPS · {stream.avg_algo_ms.toFixed(0)}ms
            </span>
          )}
          {headerExtra}
          {stream && (
            <Tooltip
              label={
                isStreamMuted
                  ? t("ui.player.voice_unmute")
                  : globalVoiceEnabled
                    ? t("ui.player.voice_mute")
                    : t("ui.player.voice_global_off")
              }
            >
              <button
                type="button"
                aria-label={isStreamMuted ? t("ui.player.voice_unmute") : t("ui.player.voice_mute")}
                onClick={() => toggleStreamMuted(stream.stream_id)}
                className={clsx(
                  "rounded-[3px] p-1 transition-colors",
                  isStreamMuted
                    ? "bg-[#d4a017]/15 text-[#d4a017] hover:bg-[#d4a017]/25"
                    : globalVoiceEnabled
                      ? "text-[#9ad9bc] hover:bg-white/10 hover:text-white"
                      : "text-[#767676] hover:bg-white/10 hover:text-white",
                )}
              >
                {isStreamMuted || !globalVoiceEnabled ? (
                  <VolumeX className="h-3.5 w-3.5" />
                ) : (
                  <Volume2 className="h-3.5 w-3.5" />
                )}
              </button>
            </Tooltip>
          )}
          <Tooltip label={t("ui.player.screenshot")}>
            <button
              type="button"
              aria-label={t("ui.player.screenshot")}
              onClick={() => captureSnapshot(`${streamId ?? "stream"}_${Date.now()}.png`)}
              className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              <Camera className="h-3.5 w-3.5" />
            </button>
          </Tooltip>
          <Tooltip label={t("ui.player.reconnect")}>
            <button
              type="button"
              aria-label={t("ui.player.reconnect")}
              onClick={reconnect}
              className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </Tooltip>
          {stream && (
            <Tooltip label={t("ui.player.restart_pipeline")}>
              <button
                type="button"
                aria-label={t("ui.player.restart_pipeline")}
                onClick={() => setConfirmRestartOpen(true)}
                className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-[#d4a017]"
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </button>
            </Tooltip>
          )}
          <Tooltip label={t("ui.player.fullscreen")}>
            <button
              type="button"
              aria-label={t("ui.player.fullscreen")}
              onClick={handleFullscreen}
              className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              <Maximize2 className="h-3.5 w-3.5" />
            </button>
          </Tooltip>
        </div>
      </div>

      {/* 视频画面区域 */}
      <div className="relative flex min-h-[180px] flex-1 items-center justify-center bg-[var(--plt-floor)]">
        {/* muted + playsInline 满足浏览器自动播放策略，确保 WebRTC 流无需手动点击即可直接起播 */}
        <video
          ref={videoRef}
          autoPlay
          muted
          playsInline
          className={clsx("h-full w-full object-contain", status !== "playing" && "opacity-25")}
        />

        {status !== "playing" && (
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center">
            <VideoOff className="h-7 w-7 text-[#767676]" />
            <div className="text-xs font-medium text-[#aaaaaa]">
              {!stream
                ? t("ui.player.select_stream_prompt")
                : status === "connecting"
                  ? t("ui.player.connecting_webrtc")
                  : t("ui.player.waiting_stream")}
            </div>
            {errorText && (
              <div className="plt-mono max-w-xs truncate rounded-[2px] border border-[#ff4136]/40 bg-[#1e2124] px-2 py-1 text-[10px] text-[#ff4136]">
                {errorText}
              </div>
            )}
          </div>
        )}

        {/* 业务自定义浮层插槽：pointer-events-none 避免遮挡底层点击聚焦与双击放大交互 */}
        {overlay && <div className="pointer-events-none absolute inset-0">{overlay}</div>}
      </div>

      {/* 底部 28px 后处理状态机紧凑进度条（仅当本流绑定了带状态机的活跃规则时渲染） */}
      <RuleStateCompactBar
        streamId={streamId}
        onExpand={onExpandRuleState ?? (onFocus ? () => onFocus() : undefined)}
      />

      {stream && (
        <ConfirmDialog
          open={confirmRestartOpen}
          title={t("ui.player.restart_pipeline")}
          message={t("ui.player.confirm_restart", { name: stream.name })}
          variant="danger"
          onCancel={() => setConfirmRestartOpen(false)}
          onConfirm={() => {
            setConfirmRestartOpen(false);
            void restartBackendStream(stream.stream_id);
          }}
        />
      )}
    </div>
  );
}
