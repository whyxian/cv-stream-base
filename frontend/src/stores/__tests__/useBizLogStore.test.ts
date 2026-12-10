import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

    // clear() resets seenIds so log-1 can be ingested again
    useBizLogStore.getState().clear();
    expect(useBizLogStore.getState().entries).toHaveLength(0);
    es1.emit("biz_log", logItem);
    expect(useBizLogStore.getState().entries).toHaveLength(1);

    // Server switch clears entries and seenIds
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
});
