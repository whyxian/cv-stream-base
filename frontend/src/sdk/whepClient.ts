export type PlayerStatus = "idle" | "connecting" | "playing" | "reconnecting" | "offline";

export interface WhepSessionCallbacks {
  onStream: (stream: MediaStream) => void;
  onStatus: (status: PlayerStatus, detail?: string) => void;
}

/**
 * 轻量级 MediaMTX WebRTC WHEP 播放会话封装。
 * Electron（Chromium）及现代浏览器原生支持，零插件即可实现低延迟播放。
 */
export class WhepSession {
  private pc: RTCPeerConnection | null = null;
  private resourceUrl: string | null = null;
  private closed = false;
  private readonly whepUrl: string;
  private readonly callbacks: WhepSessionCallbacks;

  constructor(whepUrl: string, callbacks: WhepSessionCallbacks) {
    this.whepUrl = whepUrl;
    this.callbacks = callbacks;
  }

  async start(): Promise<void> {
    if (this.closed) return;
    this.callbacks.onStatus("connecting");

    const pc = new RTCPeerConnection({
      iceServers: [],
    });
    this.pc = pc;

    pc.addTransceiver("video", { direction: "recvonly" });
    pc.addTransceiver("audio", { direction: "recvonly" });

    pc.ontrack = (event) => {
      if (this.closed) return;
      const [remoteStream] = event.streams;
      if (remoteStream) {
        this.callbacks.onStream(remoteStream);
        this.callbacks.onStatus("playing");
      }
    };

    pc.onconnectionstatechange = () => {
      if (this.closed) return;
      const state = pc.connectionState;
      if (state === "connected") {
        this.callbacks.onStatus("playing");
      } else if (state === "disconnected" || state === "failed" || state === "closed") {
        this.callbacks.onStatus("reconnecting", `WebRTC state: ${state}`);
      }
    };

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await this.waitForIceGathering(pc, 1500);

    const localSdp = pc.localDescription?.sdp;
    if (!localSdp || this.closed) {
      throw new Error("Failed to gather local SDP offer");
    }

    const res = await fetch(this.whepUrl, {
      method: "POST",
      headers: { "Content-Type": "application/sdp" },
      body: localSdp,
    });

    if (!res.ok) {
      throw new Error(`WHEP handshake failed (HTTP ${res.status})`);
    }

    const locationHeader = res.headers.get("Location");
    if (locationHeader) {
      this.resourceUrl = new URL(locationHeader, this.whepUrl).toString();
    }

    const answerSdp = await res.text();
    if (this.closed) return;
    await pc.setRemoteDescription({ type: "answer", sdp: answerSdp });
  }

  close(): void {
    this.closed = true;
    if (this.pc) {
      this.pc.ontrack = null;
      this.pc.onconnectionstatechange = null;
      this.pc.close();
      this.pc = null;
    }
    if (this.resourceUrl) {
      fetch(this.resourceUrl, { method: "DELETE" }).catch(() => {});
      this.resourceUrl = null;
    }
  }

  private waitForIceGathering(pc: RTCPeerConnection, timeoutMs: number): Promise<void> {
    if (pc.iceGatheringState === "complete") {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      const timer = window.setTimeout(() => {
        pc.removeEventListener("icegatheringstatechange", onStateChange);
        resolve();
      }, timeoutMs);

      const onStateChange = () => {
        if (pc.iceGatheringState === "complete") {
          window.clearTimeout(timer);
          pc.removeEventListener("icegatheringstatechange", onStateChange);
          resolve();
        }
      };

      pc.addEventListener("icegatheringstatechange", onStateChange);
    });
  }
}
