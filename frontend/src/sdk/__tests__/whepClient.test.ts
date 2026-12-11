import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WhepSession } from "../whepClient";

class MockRTCPeerConnection {
  iceGatheringState: RTCIceGatheringState = "complete";
  connectionState: RTCPeerConnectionState = "new";
  localDescription: RTCSessionDescription | null = null;
  ontrack: ((ev: RTCTrackEvent) => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  setRemoteDescription = vi.fn().mockResolvedValue(undefined);
  close = vi.fn();
  static instances: MockRTCPeerConnection[] = [];

  constructor() {
    MockRTCPeerConnection.instances.push(this);
  }

  addTransceiver(): RTCRtpTransceiver {
    return {} as RTCRtpTransceiver;
  }

  async createOffer(): Promise<RTCSessionDescriptionInit> {
    return { type: "offer", sdp: "v=0\r\nmock-offer" };
  }

  async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
    this.localDescription = desc as RTCSessionDescription;
  }

  addEventListener(): void {}
  removeEventListener(): void {}
}

describe("WhepSession", () => {
  const originalRtc = globalThis.RTCPeerConnection;
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    MockRTCPeerConnection.instances = [];
    vi.stubGlobal("RTCPeerConnection", MockRTCPeerConnection);
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.stubGlobal("RTCPeerConnection", originalRtc);
    vi.stubGlobal("fetch", originalFetch);
    vi.restoreAllMocks();
  });

  it("sends DELETE when close() is called while POST SDP handshake is in flight", async () => {
    let resolvePost!: (res: Response) => void;
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return new Promise<Response>((resolve) => {
          resolvePost = resolve;
        });
      }
      return Promise.resolve(new Response(null, { status: 204 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const session = new WhepSession("http://127.0.0.1:8889/cam1/whep", {
      onStream: vi.fn(),
      onStatus: vi.fn(),
    });

    const startPromise = session.start();
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    session.close();

    resolvePost(
      new Response("v=0\r\nmock-answer", {
        status: 201,
        headers: { Location: "/cam1/whep/session-123" },
      }),
    );

    await startPromise;

    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8889/cam1/whep/session-123",
      expect.objectContaining({
        method: "DELETE",
        keepalive: true,
      }),
    );
    expect(MockRTCPeerConnection.instances[0].setRemoteDescription).not.toHaveBeenCalled();
  });

  it("aborts browser fetch() after 10s handshake timeout", async () => {
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(init.signal?.reason ?? new Error("Aborted"));
        });
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const session = new WhepSession("http://127.0.0.1:8889/cam1/whep", {
      onStream: vi.fn(),
      onStatus: vi.fn(),
    });

    const startPromise = session.start();
    const caught = startPromise.catch((err: unknown) => err);
    await vi.advanceTimersByTimeAsync(10_000);

    const err = await caught;
    expect(err).toBeInstanceOf(Error);
    expect((err as Error).message).toContain("WHEP handshake timeout");
  });

  it("deduplicates ontrack and debounces disconnected state for 3s", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response("v=0\r\nmock-answer", {
        status: 201,
        headers: { Location: "/cam1/whep/s1" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const onStream = vi.fn();
    const onStatus = vi.fn();
    const session = new WhepSession("http://127.0.0.1:8889/cam1/whep", { onStream, onStatus });
    await session.start();

    const pc = MockRTCPeerConnection.instances[0];
    const stopTrack = vi.fn();
    const sharedStream = {
      id: "stream-1",
      getVideoTracks: () => [{ kind: "video", stop: stopTrack }],
      getTracks: () => [{ kind: "video", stop: stopTrack }],
    } as unknown as MediaStream;
    pc.ontrack?.({
      streams: [sharedStream],
      track: { kind: "video", stop: stopTrack } as unknown as MediaStreamTrack,
    } as unknown as RTCTrackEvent);
    pc.ontrack?.({
      streams: [sharedStream],
      track: { kind: "audio", stop: vi.fn() } as unknown as MediaStreamTrack,
    } as unknown as RTCTrackEvent);
    expect(onStream).toHaveBeenCalledTimes(1);

    // Separate audio-only MediaStream must not overwrite already delivered video stream
    const audioOnlyStream = {
      id: "audio-only",
      getVideoTracks: () => [],
      getTracks: () => [{ kind: "audio", stop: vi.fn() }],
    } as unknown as MediaStream;
    pc.ontrack?.({
      streams: [audioOnlyStream],
      track: { kind: "audio", stop: vi.fn() } as unknown as MediaStreamTrack,
    } as unknown as RTCTrackEvent);
    expect(onStream).toHaveBeenCalledTimes(1);

    // Transient disconnect recovered within 3s should not trigger reconnecting
    pc.connectionState = "disconnected";
    pc.onconnectionstatechange?.();
    vi.advanceTimersByTime(2000);
    expect(onStatus).not.toHaveBeenCalledWith("reconnecting", expect.anything());

    pc.connectionState = "connected";
    pc.onconnectionstatechange?.();
    vi.advanceTimersByTime(2000);
    expect(onStatus).not.toHaveBeenCalledWith("reconnecting", expect.anything());

    // Sustained disconnect >= 3s triggers reconnecting
    pc.connectionState = "disconnected";
    pc.onconnectionstatechange?.();
    vi.advanceTimersByTime(3000);
    expect(onStatus).toHaveBeenCalledWith("reconnecting", "WebRTC state: disconnected");

    session.close();
    expect(stopTrack).toHaveBeenCalledTimes(1);
  });
});
