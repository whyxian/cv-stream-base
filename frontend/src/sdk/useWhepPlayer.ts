import { useCallback, useEffect, useRef, useState } from "react";
import { WhepSession, type PlayerStatus } from "./whepClient";

export type { PlayerStatus };

export interface UseWhepPlayerResult {
  status: PlayerStatus;
  errorText: string | null;
  reconnect: () => void;
  captureSnapshot: (filename?: string) => void;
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

  const reconnect = useCallback(() => {
    setNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    let cancelled = false;
    let attempt = 0;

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

    if (!whepUrl) {
      cleanup();
      setStatus("offline");
      setErrorText(null);
      return;
    }

    const connect = async () => {
      if (cancelled) return;
      cleanup();

      const session = new WhepSession(whepUrl, {
        onStream: (mediaStream) => {
          if (cancelled) return;
          attempt = 0;
          setErrorText(null);
          if (videoRef.current) {
            videoRef.current.srcObject = mediaStream;
            videoRef.current.play().catch(() => {});
          }
        },
        onStatus: (nextStatus, detail) => {
          if (cancelled) return;
          setStatus(nextStatus);
          if (nextStatus === "reconnecting") {
            setErrorText(detail ?? "连接已断开，正在重连...");
            scheduleRetry();
          }
        },
      });
      sessionRef.current = session;

      try {
        await session.start();
      } catch (err) {
        if (cancelled) return;
        const msg = err instanceof Error ? err.message : String(err);
        setErrorText(msg);
        setStatus("reconnecting");
        scheduleRetry();
      }
    };

    const scheduleRetry = () => {
      if (cancelled || retryTimerRef.current !== null) return;
      attempt += 1;
      const delayMs = Math.min(15000, 1000 * Math.pow(1.6, attempt - 1));
      retryTimerRef.current = window.setTimeout(() => {
        retryTimerRef.current = null;
        void connect();
      }, delayMs);
    };

    void connect();

    return () => {
      cancelled = true;
      cleanup();
    };
  }, [whepUrl, videoRef, nonce]);

  const captureSnapshot = useCallback(
    (filename = "snapshot.png") => {
      const video = videoRef.current;
      if (!video || video.videoWidth === 0 || video.videoHeight === 0) return;
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      const link = document.createElement("a");
      link.download = filename;
      link.href = canvas.toDataURL("image/png");
      link.click();
    },
    [videoRef],
  );

  return { status, errorText, reconnect, captureSnapshot };
}
