import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setApiClientToken } from "../../sdk/api";
import { useBizLogStore } from "../useBizLogStore";

class MockEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: MockEventSource[] = [];

  readyState = MockEventSource.CONNECTING;
  onopen: ((ev: Event) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  close = vi.fn(() => {
    this.readyState = MockEventSource.CLOSED;
  });
  private listeners = new Map<string, Array<(ev: MessageEvent<string>) => void>>();
  readonly url: string;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, cb: (ev: MessageEvent<string>) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(cb);
    this.listeners.set(type, list);
  }

  emit(type: string, data: unknown): void {
    const list = this.listeners.get(type) ?? [];
    const ev = { data: JSON.stringify(data) } as MessageEvent<string>;
    for (const cb of list) cb(ev);
  }
}

describe("useBizLogStore", () => {
  const originalEventSource = globalThis.EventSource;

  beforeEach(() => {
    MockEventSource.instances = [];
    vi.stubGlobal("EventSource", MockEventSource);
    vi.useFakeTimers();
    useBizLogStore.getState().disconnect();
    useBizLogStore.getState().clear();
  });

  afterEach(() => {
    useBizLogStore.getState().disconnect();
    vi.useRealTimers();
    vi.stubGlobal("EventSource", originalEventSource);
    vi.restoreAllMocks();
  });

  it("reconnects with exponential backoff when EventSource enters CLOSED", () => {
    useBizLogStore.getState().connect("http://127.0.0.1:8000");
    expect(MockEventSource.instances).toHaveLength(1);

    const es1 = MockEventSource.instances[0];
    es1.readyState = MockEventSource.CLOSED;
    es1.onerror?.(new Event("error"));
    expect(useBizLogStore.getState().sseStatus).toBe("connecting");

    // 1st backoff: 1000ms
    vi.advanceTimersByTime(999);
    expect(MockEventSource.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(MockEventSource.instances).toHaveLength(2);

    const es2 = MockEventSource.instances[1];
    es2.readyState = MockEventSource.CLOSED;
    es2.onerror?.(new Event("error"));

    // 2nd backoff: 2000ms
    vi.advanceTimersByTime(1999);
    expect(MockEventSource.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(MockEventSource.instances).toHaveLength(3);

    // onopen resets backoff
    const es3 = MockEventSource.instances[2];
    es3.readyState = MockEventSource.OPEN;
    es3.onopen?.(new Event("open"));
    expect(useBizLogStore.getState().sseStatus).toBe("connected");
  });

  it("clears seenIds in clear() and disconnect(), and clears entries on server switch", () => {
    useBizLogStore.getState().connect("http://127.0.0.1:8000");
    const es1 = MockEventSource.instances[0];
    const logItem = {
      id: "log-1",
      ts: "2026-01-01T00:00:00Z",
      stream_id: "cam1",
      level: "INFO",
      event: "test",
      message: "hello",
    };

    es1.emit("biz_log", logItem);
    es1.emit("biz_log", logItem);
    expect(useBizLogStore.getState().entries).toHaveLength(1);

    // clear() records cleared IDs so log-1 is not resurrected, while new log-2 is ingested
    useBizLogStore.getState().clear();
    expect(useBizLogStore.getState().entries).toHaveLength(0);
    es1.emit("biz_log", logItem);
    expect(useBizLogStore.getState().entries).toHaveLength(0);
    es1.emit("biz_log", { ...logItem, id: "log-2" });
    expect(useBizLogStore.getState().entries).toHaveLength(1);

    // Server switch clears entries, seenIds, and clearedIds
    useBizLogStore.getState().connect("http://127.0.0.1:8001");
    expect(useBizLogStore.getState().entries).toHaveLength(0);
    const es2 = MockEventSource.instances[1];
    es2.emit("biz_log", logItem);
    expect(useBizLogStore.getState().entries).toHaveLength(1);

    // disconnect() clears seenIds so reconnecting to same server can re-ingest log-1 after clear
    useBizLogStore.getState().disconnect();
    useBizLogStore.setState({ entries: [] });
    useBizLogStore.getState().connect("http://127.0.0.1:8001");
    const es3 = MockEventSource.instances[2];
    es3.emit("biz_log", logItem);
    expect(useBizLogStore.getState().entries).toHaveLength(1);
  });

  it("clears per-stream seenIds in clear(streamId) and seeds seenIds on same-server reconnect", () => {
    useBizLogStore.getState().connect("http://127.0.0.1:8000");
    const es1 = MockEventSource.instances[0];
    const cam1Log = {
      id: "cam1-1",
      ts: "2026-01-01T00:00:00Z",
      stream_id: "cam1",
      level: "INFO",
      message: "cam1",
    };
    const cam2Log = {
      id: "cam2-1",
      ts: "2026-01-01T00:00:01Z",
      stream_id: "cam2",
      level: "INFO",
      message: "cam2",
    };

    es1.emit("biz_log", cam1Log);
    es1.emit("biz_log", cam2Log);
    expect(useBizLogStore.getState().entries).toHaveLength(2);

    // clear("cam1") removes cam1-1 and prevents resurrecting it, while new cam1-2 is ingested
    useBizLogStore.getState().clear("cam1");
    expect(useBizLogStore.getState().entries).toHaveLength(1);
    es1.emit("biz_log", cam1Log);
    expect(useBizLogStore.getState().entries).toHaveLength(1);
    es1.emit("biz_log", { ...cam1Log, id: "cam1-2" });
    expect(useBizLogStore.getState().entries).toHaveLength(2);

    // Same-server reconnect with new token seeds seenIds from kept entries and sanitizes connectedUrl
    setApiClientToken("next-token");
    useBizLogStore.getState().connect("http://127.0.0.1:8000");
    const es2 = MockEventSource.instances[1];
    expect(es2.url).toContain("token=next-token");
    expect(useBizLogStore.getState().connectedUrl).not.toContain("token=");

    // Stale es1 events are ignored
    es1.emit("biz_log", { ...cam1Log, id: "stale-from-es1" });
    expect(useBizLogStore.getState().entries).toHaveLength(2);

    // Replayed cam1-2 / cam2-1 on es2 are deduplicated
    es2.emit("biz_log", { ...cam1Log, id: "cam1-2" });
    es2.emit("biz_log", cam2Log);
    expect(useBizLogStore.getState().entries).toHaveLength(2);
    setApiClientToken("");
  });

  it("matches related_stream_ids in clear(streamId) for multi-camera rule logs", () => {
    useBizLogStore.getState().connect("http://127.0.0.1:8000");
    const es = MockEventSource.instances[0];
    const jointLog = {
      id: "joint-1",
      ts: "2026-01-01T00:00:02Z",
      stream_id: "cam2",
      related_stream_ids: ["cam1", "cam2"],
      rule_id: "station_a_dual_fsm",
      rule_name: "A工位双视角",
      rule_scope: "multi",
      level: "WARNING",
      message: "joint alert",
    };

    es.emit("biz_log", jointLog);
    expect(useBizLogStore.getState().entries).toHaveLength(1);

    useBizLogStore.getState().clear("cam1");
    expect(useBizLogStore.getState().entries).toHaveLength(0);
  });

  it("falls back to 30s slow keepalive after consecutive fast failures and supports manual reconnect", () => {
    useBizLogStore.getState().connect("http://127.0.0.1:8000");
    for (let i = 0; i < 4; i++) {
      const es = MockEventSource.instances[i];
      es.readyState = MockEventSource.CLOSED;
      es.onerror?.(new Event("error"));
      vi.advanceTimersByTime(1000 * 2 ** i);
    }
    expect(MockEventSource.instances).toHaveLength(5);

    const es5 = MockEventSource.instances[4];
    es5.readyState = MockEventSource.CLOSED;
    es5.onerror?.(new Event("error"));
    expect(useBizLogStore.getState().sseStatus).toBe("disconnected");
    expect(useBizLogStore.getState().connectedUrl).not.toBeNull();

    vi.advanceTimersByTime(29_999);
    expect(MockEventSource.instances).toHaveLength(5);
    vi.advanceTimersByTime(1);
    expect(MockEventSource.instances).toHaveLength(6);

    useBizLogStore.getState().reconnect();
    expect(MockEventSource.instances).toHaveLength(7);
  });

  it("reconnects cleanly in same-origin mode when apiBaseUrl is empty string", () => {
    useBizLogStore.getState().connect("");
    expect(MockEventSource.instances).toHaveLength(1);
    useBizLogStore.getState().reconnect();
    expect(MockEventSource.instances).toHaveLength(2);
  });
});
