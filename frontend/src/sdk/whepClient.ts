export type PlayerStatus = "idle" | "connecting" | "playing" | "reconnecting" | "offline";

export interface WhepSessionCallbacks {
  onStream: (stream: MediaStream) => void;
  onStatus: (status: PlayerStatus, detail?: string) => void;
}

interface ElectronWhepBridge {
  whepPost?: (
    url: string,
    sdp: string,
  ) => Promise<{ ok: boolean; status: number; location: string | null; sdp: string }>;
  whepDelete?: (url: string) => Promise<void>;
}

// 读取 Electron preload 注入的桌面端桥接对象；普通浏览器环境下返回 undefined
function getDesktopBridge(): ElectronWhepBridge | undefined {
  return (window as Window & { cvDesktop?: ElectronWhepBridge }).cvDesktop;
}

const WHEP_HANDSHAKE_TIMEOUT_MS = 10_000;
const DISCONNECT_GRACE_MS = 3_000;

/**
 * 轻量级 MediaMTX WebRTC WHEP 播放会话封装。
 * Electron（Chromium）及现代浏览器原生支持，零插件即可实现低延迟播放。
 */
export class WhepSession {
  private pc: RTCPeerConnection | null = null;
  private resourceUrl: string | null = null;
  private closed = false;
  private deliveredStream: MediaStream | null = null;
  private hasDeliveredVideo = false;
  private disconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private handshakeAbort: AbortController | null = null;
  private cancelIceGathering: (() => void) | null = null;
  private readonly whepUrl: string;
  private readonly callbacks: WhepSessionCallbacks;

  constructor(whepUrl: string, callbacks: WhepSessionCallbacks) {
    this.whepUrl = whepUrl;
    this.callbacks = callbacks;
  }

  async start(): Promise<void> {
    if (this.closed || this.pc) return;
    this.callbacks.onStatus("connecting");

    // 1) 创建仅接收（recvonly）音视频轨道的 PeerConnection；内网直连 MediaMTX 无需配置外部 STUN/TURN
    const pc = new RTCPeerConnection({
      iceServers: [],
    });
    this.pc = pc;

    try {
      pc.addTransceiver("video", { direction: "recvonly" });
      pc.addTransceiver("audio", { direction: "recvonly" });

      // 2) 监听远端媒体轨道与连接状态变化：合并先到/后到的独立音视频轨道，避免覆盖或丢失轨道
      pc.ontrack = (event) => {
        if (this.closed) return;
        const remoteStream = event.streams[0] ?? new MediaStream([event.track]);
        const isVideoStream =
          (remoteStream.getVideoTracks?.().length ?? 0) > 0 || event.track?.kind === "video";

        if (this.deliveredStream) {
          if (this.deliveredStream === remoteStream) {
            if (isVideoStream && !this.hasDeliveredVideo) {
              this.hasDeliveredVideo = true;
            }
            return;
          }
          if (this.hasDeliveredVideo && !isVideoStream) {
            if (
              event.track &&
              !this.deliveredStream.getTracks?.().some((track) => track.id === event.track.id)
            ) {
              this.deliveredStream.addTrack?.(event.track);
            }
            return;
          }
          if (!this.hasDeliveredVideo && isVideoStream) {
            for (const existingTrack of this.deliveredStream.getTracks?.() ?? []) {
              if (!remoteStream.getTracks?.().some((track) => track.id === existingTrack.id)) {
                remoteStream.addTrack?.(existingTrack);
              }
            }
          }
        }

        if (isVideoStream) {
          this.hasDeliveredVideo = true;
        }
        this.deliveredStream = remoteStream;
        this.callbacks.onStream(remoteStream);
        this.callbacks.onStatus("playing");
      };

      pc.oniceconnectionstatechange = () => {
        if (this.closed) return;
        if (pc.iceConnectionState === "failed") {
          this.clearDisconnectTimer();
          this.callbacks.onStatus("reconnecting", "WebRTC ICE state: failed");
        }
      };

      pc.onconnectionstatechange = () => {
        if (this.closed) return;
        const state = pc.connectionState;
        if (state === "connected") {
          this.clearDisconnectTimer();
          this.callbacks.onStatus("playing");
        } else if (state === "disconnected") {
          // 短暂网络抖动给予 3s 宽限期，若未恢复再触发重连
          if (this.disconnectTimer === null) {
            this.disconnectTimer = globalThis.setTimeout(() => {
              this.disconnectTimer = null;
              if (!this.closed && this.pc?.connectionState === "disconnected") {
                this.callbacks.onStatus("reconnecting", "WebRTC state: disconnected");
              }
            }, DISCONNECT_GRACE_MS);
          }
        } else if (state === "failed" || state === "closed") {
          this.clearDisconnectTimer();
          this.callbacks.onStatus("reconnecting", `WebRTC state: ${state}`);
        }
      };

      // 3) 生成本地 SDP Offer 并等待 ICE 候选收集（带 1.5s 超时兜底，避免慢网卡导致握手长时间阻塞）
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await this.waitForIceGathering(pc, 1500);

      if (this.closed) return;
      const localSdp = pc.localDescription?.sdp;
      if (!localSdp) {
        throw new Error("Failed to gather local SDP offer");
      }

      // 4) 发送 WHEP SDP 握手：Electron 桌面端经主进程 IPC 代发以绕过 file:// Sec-Fetch-Site 403，Web 端直接 fetch（带 10s 超时）
      const bridge = getDesktopBridge();
      let answerSdp: string;
      let locationHeader: string | null = null;

      if (bridge?.whepPost) {
        const res = await bridge.whepPost(this.whepUrl, localSdp);
        if (!res.ok) {
          throw new Error(`WHEP handshake failed (HTTP ${res.status})`);
        }
        locationHeader = res.location;
        answerSdp = res.sdp;
      } else {
        const controller = new AbortController();
        this.handshakeAbort = controller;
        const timeoutId = globalThis.setTimeout(() => {
          controller.abort(new Error("WHEP handshake timeout"));
        }, WHEP_HANDSHAKE_TIMEOUT_MS);
        try {
          const res = await fetch(this.whepUrl, {
            method: "POST",
            headers: { "Content-Type": "application/sdp" },
            body: localSdp,
            signal: controller.signal,
          });
          if (!res.ok) {
            throw new Error(`WHEP handshake failed (HTTP ${res.status})`);
          }
          locationHeader = res.headers.get("Location");
          answerSdp = await res.text();
        } finally {
          globalThis.clearTimeout(timeoutId);
          if (this.handshakeAbort === controller) {
            this.handshakeAbort = null;
          }
        }
      }

      // 5) 解析 Location 头保存 WHEP 会话资源 URL；支持同源相对路径如 /whep/...
      const baseUrl =
        typeof window !== "undefined" && window.location?.href
          ? new URL(this.whepUrl, window.location.href).toString()
          : this.whepUrl;
      const resolvedResourceUrl = locationHeader
        ? new URL(locationHeader, baseUrl).toString()
        : null;

      if (this.closed) {
        if (resolvedResourceUrl) {
          this.deleteResource(resolvedResourceUrl);
        }
        return;
      }

      if (resolvedResourceUrl) {
        this.resourceUrl = resolvedResourceUrl;
      }

      await pc.setRemoteDescription({ type: "answer", sdp: answerSdp });
    } catch (err) {
      this.close();
      throw err;
    }
  }

  close(): void {
    // 1) 标记已关闭并清理定时器、握手请求与事件回调，防止异步回调在会话销毁后污染上层状态
    this.closed = true;
    this.hasDeliveredVideo = false;
    this.clearDisconnectTimer();
    if (this.cancelIceGathering) {
      this.cancelIceGathering();
      this.cancelIceGathering = null;
    }
    if (this.handshakeAbort) {
      this.handshakeAbort.abort(new Error("WHEP session closed"));
      this.handshakeAbort = null;
    }
    if (this.deliveredStream) {
      for (const track of this.deliveredStream.getTracks?.() ?? []) {
        track.stop();
      }
      this.deliveredStream = null;
    }
    if (this.pc) {
      for (const receiver of this.pc.getReceivers?.() ?? []) {
        receiver.track?.stop();
      }
      this.pc.ontrack = null;
      this.pc.onconnectionstatechange = null;
      this.pc.oniceconnectionstatechange = null;
      this.pc.close();
      this.pc = null;
    }
    // 2) 主动向 MediaMTX 发送 DELETE 释放服务端 WHEP 会话资源（忽略关闭时的网络异常）
    if (this.resourceUrl) {
      const target = this.resourceUrl;
      this.resourceUrl = null;
      this.deleteResource(target);
    }
  }

  private clearDisconnectTimer(): void {
    if (this.disconnectTimer !== null) {
      globalThis.clearTimeout(this.disconnectTimer);
      this.disconnectTimer = null;
    }
  }

  private deleteResource(targetUrl: string): void {
    const bridge = getDesktopBridge();
    if (bridge?.whepDelete) {
      bridge.whepDelete(targetUrl).catch(() => {});
    } else {
      const signal =
        typeof AbortSignal !== "undefined" && "timeout" in AbortSignal
          ? AbortSignal.timeout(5_000)
          : undefined;
      fetch(targetUrl, {
        method: "DELETE",
        keepalive: true,
        signal,
      }).catch(() => {});
    }
  }

  /**
   * 等待 ICE 候选收集完成，超过 timeoutMs 后直接放行。
   * 局域网场景下首批 host 候选通常已足够建连，超时兜底可避免首帧起播被无效网卡拖慢。
   */
  private waitForIceGathering(pc: RTCPeerConnection, timeoutMs: number): Promise<void> {
    if (pc.iceGatheringState === "complete") {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      const finish = () => {
        globalThis.clearTimeout(timer);
        pc.removeEventListener("icegatheringstatechange", onStateChange);
        if (this.cancelIceGathering === finish) {
          this.cancelIceGathering = null;
        }
        resolve();
      };

      const timer = globalThis.setTimeout(finish, timeoutMs);

      const onStateChange = () => {
        if (pc.iceGatheringState === "complete") {
          finish();
        }
      };

      this.cancelIceGathering = finish;
      pc.addEventListener("icegatheringstatechange", onStateChange);
    });
  }
}
