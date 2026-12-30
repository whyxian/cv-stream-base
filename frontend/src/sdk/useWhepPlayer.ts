import { useCallback, useEffect, useRef, useState } from "react";
import { t } from "../i18n";
import { type PlayerStatus, WhepSession } from "./whepClient";

export type { PlayerStatus };

export interface UseWhepPlayerResult {
  status: PlayerStatus;
  errorText: string | null;
  reconnect: () => void;
  captureSnapshot: (filename?: string) => void;
}

/** 计算指数退避 + ±30% 随机抖动重连间隔（防止服务重启后多路画面同步重连风暴）。 */
export function computeRetryDelayMs(attempt: number, rng: () => number = Math.random): number {
  const base = Math.min(15_000, 1_000 * 1.6 ** Math.max(0, attempt - 1));
  const jitter = 0.7 + rng() * 0.6;
  return Math.max(500, Math.round(base * jitter));
}

/**
 * 无 UI 耦合的 WebRTC WHEP 播放 Hook，内置断线自动指数退避重连与画面截图能力。
 */
export function useWhepPlayer(
  whepUrl: string | undefined,
  videoRef: React.RefObject<HTMLVideoElement | null>,
): UseWhepPlayerResult {
  const [status, setStatus] = useState<PlayerStatus>("idle");
  const [errorText, setErrorText] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const sessionRef = useRef<WhepSession | null>(null);
  const retryTimerRef = useRef<number | null>(null);

  // 通过递增 nonce 触发 Effect 重建会话，供外部“手动重连”动作使用
  const reconnect = useCallback(() => {
    setNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    void nonce;
    let cancelled = false;
    let attempt = 0;
    let pendingReconnectOnVisible = false;

    // 1) 统一清理函数：取消挂起的重连定时器、关闭当前 WHEP 会话并清空 video.srcObject
    const cleanup = () => {
      if (retryTimerRef.current !== null) {
        window.clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
      if (sessionRef.current) {
        sessionRef.current.close();
        sessionRef.current = null;
      }
      if (videoRef.current) {
        videoRef.current.srcObject = null;
      }
    };

    // 2) 无有效 WHEP 地址（流未运行或未开启推流）时直接标记 offline 并停止重连
    if (!whepUrl) {
      cleanup();
      setStatus("offline");
      setErrorText(null);
      return;
    }

    // 3) 建立 WHEP 会话：先清理旧连接，再绑定流到达与状态机回调
    const connect = async () => {
      if (cancelled) return;
      cleanup();

      const session = new WhepSession(whepUrl, {
        onStream: (mediaStream) => {
          if (cancelled || sessionRef.current !== session) return;
          // 首帧媒体流到达后归零退避计数，并尝试自动播放（若触发自动播放策略拦截则静音重试）
          attempt = 0;
          setErrorText(null);
          const video = videoRef.current;
          if (video) {
            video.srcObject = mediaStream;
            video.play().catch((err: unknown) => {
              if (err instanceof DOMException && err.name === "NotAllowedError" && !video.muted) {
                video.muted = true;
                video.play().catch(() => {});
              }
            });
          }
        },
        onStatus: (nextStatus, detail) => {
          if (cancelled || sessionRef.current !== session) return;
          setStatus(nextStatus);
          if (nextStatus === "playing") {
            attempt = 0;
            setErrorText(null);
            if (retryTimerRef.current !== null) {
              window.clearTimeout(retryTimerRef.current);
              retryTimerRef.current = null;
            }
          } else if (nextStatus === "reconnecting") {
            setErrorText(detail ?? t("ui.sdk.whep_disconnected"));
            scheduleRetry();
          }
        },
      });
      sessionRef.current = session;

      try {
        await session.start();
      } catch (err) {
        if (cancelled || sessionRef.current !== session) return;
        const msg = err instanceof Error ? err.message : String(err);
        setErrorText(msg);
        setStatus("reconnecting");
        scheduleRetry();
      }
    };

    // 4) 指数退避 + ±30% Jitter 重连调度；后台标签页不可见时暂停排期，切回前台立即重连
    const scheduleRetry = () => {
      if (cancelled || retryTimerRef.current !== null) return;
      if (typeof document !== "undefined" && document.hidden) {
        pendingReconnectOnVisible = true;
        return;
      }
      pendingReconnectOnVisible = false;
      attempt += 1;
      const delayMs = computeRetryDelayMs(attempt);
      retryTimerRef.current = window.setTimeout(() => {
        retryTimerRef.current = null;
        void connect();
      }, delayMs);
    };

    const handleVisibilityChange = () => {
      if (!document.hidden && pendingReconnectOnVisible && !cancelled) {
        pendingReconnectOnVisible = false;
        attempt = 0;
        void connect();
      }
    };

    const handlePageHide = () => {
      sessionRef.current?.close();
    };
    window.addEventListener("pagehide", handlePageHide);
    document.addEventListener("visibilitychange", handleVisibilityChange);

    void connect();

    // 5) 组件卸载或 whepUrl/nonce 变更时置 cancelled，防止旧会话异步回调污染新连接
    return () => {
      cancelled = true;
      window.removeEventListener("pagehide", handlePageHide);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      cleanup();
    };
  }, [whepUrl, videoRef, nonce]);

  // 利用离屏 Canvas 按视频原始分辨率截取当前帧，并触发浏览器 PNG 文件下载
  const captureSnapshot = useCallback(
    (filename = "snapshot.png") => {
      const video = videoRef.current;
      if (!video || video.videoWidth === 0 || video.videoHeight === 0) return;
      const safeFilename =
        filename
          .replace(/[/\\?%*:|"<>]/g, "_")
          .replace(/^\.+/, "")
          .trim() || "snapshot.png";
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      try {
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        canvas.toBlob((blob) => {
          if (!blob) return;
          const url = URL.createObjectURL(blob);
          const link = document.createElement("a");
          link.download = safeFilename;
          link.href = url;
          document.body.appendChild(link);
          link.click();
          link.remove();
          window.setTimeout(() => URL.revokeObjectURL(url), 5000);
        }, "image/png");
      } catch {
        // 忽略画布绘制或导出失败
      }
    },
    [videoRef],
  );

  return { status, errorText, reconnect, captureSnapshot };
}
