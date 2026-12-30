import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { computeRetryDelayMs } from "../useWhepPlayer";
import { WhepSession } from "../whepClient";

class MockRTCPeerConnection {
  iceGatheringState: RTCIceGatheringState = "complete";
  connectionState: RTCPeerConnectionState = "new";
  localDescription: RTCSessionDescription | null = null;
  ontrack: ((ev: RTCTrackEvent) => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  oniceconnectionstatechange: (() => void) | null = null;
  iceConnectionState: RTCIceConnectionState = "new";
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
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "http://127.0.0.1:8889/cam1/whep",
        expect.objectContaining({ method: "POST" }),
      );
    });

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
    const addedTracks: MediaStreamTrack[] = [];
    const sharedStream = {
      id: "stream-1",
      getVideoTracks: () => [{ id: "v1", kind: "video", stop: stopTrack }],
      getTracks: () => [{ id: "v1", kind: "video", stop: stopTrack }, ...addedTracks],
      addTrack: vi.fn((track: MediaStreamTrack) => {
        addedTracks.push(track);
      }),
    } as unknown as MediaStream;
    pc.ontrack?.({
      streams: [sharedStream],
      track: { id: "v1", kind: "video", stop: stopTrack } as unknown as MediaStreamTrack,
    } as unknown as RTCTrackEvent);
    pc.ontrack?.({
      streams: [sharedStream],
      track: { id: "a1", kind: "audio", stop: vi.fn() } as unknown as MediaStreamTrack,
    } as unknown as RTCTrackEvent);
    expect(onStream).toHaveBeenCalledTimes(1);

    // Separate audio-only MediaStream adds audio track to deliveredStream without overwriting video
    const separateAudioTrack = {
      id: "a2",
      kind: "audio",
      stop: vi.fn(),
    } as unknown as MediaStreamTrack;
    const audioOnlyStream = {
      id: "audio-only",
      getVideoTracks: () => [],
      getTracks: () => [separateAudioTrack],
    } as unknown as MediaStream;
    pc.ontrack?.({
      streams: [audioOnlyStream],
      track: separateAudioTrack,
    } as unknown as RTCTrackEvent);
    expect(onStream).toHaveBeenCalledTimes(1);
    expect(sharedStream.addTrack).toHaveBeenCalledWith(separateAudioTrack);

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

    // ICE failed triggers reconnecting immediately
    pc.iceConnectionState = "failed";
    pc.oniceconnectionstatechange?.();
    expect(onStatus).toHaveBeenCalledWith("reconnecting", "WebRTC ICE state: failed");

    session.close();
    expect(stopTrack).toHaveBeenCalledTimes(1);
  });

  it("combines audio track arrived before video and guards re-entrant start()", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response("v=0\r\nmock-answer", {
        status: 201,
        headers: { Location: "/cam1/whep/s2" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const onStream = vi.fn();
    const session = new WhepSession("http://127.0.0.1:8889/cam1/whep", {
      onStream,
      onStatus: vi.fn(),
    });

    await session.start();
    // Re-entrant start() must be a no-op
    await session.start();
    expect(MockRTCPeerConnection.instances).toHaveLength(1);

    const pc = MockRTCPeerConnection.instances[0];
    const audioTrack = {
      id: "a-first",
      kind: "audio",
      stop: vi.fn(),
    } as unknown as MediaStreamTrack;
    const videoTrack = {
      id: "v-second",
      kind: "video",
      stop: vi.fn(),
    } as unknown as MediaStreamTrack;
    const audioStream = {
      id: "audio-stream",
      getVideoTracks: () => [],
      getTracks: () => [audioTrack],
    } as unknown as MediaStream;
    const videoTracks = [videoTrack];
    const videoStream = {
      id: "video-stream",
      getVideoTracks: () => [videoTrack],
      getTracks: () => videoTracks,
      addTrack: vi.fn((t: MediaStreamTrack) => {
        videoTracks.push(t);
      }),
    } as unknown as MediaStream;

    pc.ontrack?.({ streams: [audioStream], track: audioTrack } as unknown as RTCTrackEvent);
    expect(onStream).toHaveBeenCalledWith(audioStream);

    pc.ontrack?.({ streams: [videoStream], track: videoTrack } as unknown as RTCTrackEvent);
    expect(videoStream.addTrack).toHaveBeenCalledWith(audioTrack);
    expect(onStream).toHaveBeenCalledWith(videoStream);

    session.close();
  });

  it("computeRetryDelayMs applies +-30% jitter and caps backoff at 15s base", () => {
    expect(computeRetryDelayMs(1, () => 0)).toBe(700);
    expect(computeRetryDelayMs(1, () => 0.5)).toBe(1000);
    expect(computeRetryDelayMs(1, () => 1)).toBe(1300);
    expect(computeRetryDelayMs(20, () => 0)).toBe(10_500);
    expect(computeRetryDelayMs(20, () => 1)).toBe(19_500);
  });
});
