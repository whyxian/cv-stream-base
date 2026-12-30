import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  downloadBizLogFile,
  fetchStreams,
  probeRtsp,
  setApiClientToken,
  updateShiftConfigs,
  verifyAuth,
} from "../api";

describe("sdk/api", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    setApiClientToken("");
    vi.useFakeTimers();
  });

  afterEach(() => {
    setApiClientToken("");
    vi.useRealTimers();
    vi.stubGlobal("fetch", originalFetch);
    vi.restoreAllMocks();
  });

  it("verifyAuth sends X-API-Key override and parses bare JSON 2xx response", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const res = await verifyAuth("http://127.0.0.1:8000/", "  secret-key  ");
    expect(res).toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/api/auth/verify",
      expect.objectContaining({
        method: "GET",
        headers: expect.objectContaining({
          "X-API-Key": "secret-key",
        }),
      }),
    );
  });

  it("parseError extracts error envelope code/message/trace_id and X-Request-Id fallback", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            code: "AUTH_UNAUTHORIZED",
            message: "Invalid or missing API token",
            trace_id: "rid-auth-01",
            data: null,
          }),
          { status: 401 },
        ),
      ),
    );
    await expect(fetchStreams("http://127.0.0.1:8000")).rejects.toMatchObject({
      name: "ApiError",
      code: "AUTH_UNAUTHORIZED",
      status: 401,
      traceId: "rid-auth-01",
      message: "Invalid or missing API token",
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            code: "E-SYS-001",
            message: "Internal server error (trace_id: abc123def456)",
            trace_id: "abc123def456",
            data: { trace_id: "abc123def456" },
          }),
          { status: 500, headers: { "X-Request-Id": "abc123def456" } },
        ),
      ),
    );
    try {
      await fetchStreams("http://127.0.0.1:8000");
      expect.unreachable("Expected ApiError");
    } catch (err) {
      expect(err).toBeInstanceOf(ApiError);
      expect((err as ApiError).code).toBe("E-SYS-001");
      expect((err as ApiError).traceId).toBe("abc123def456");
    }

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        new Response("Bad Gateway", {
          status: 502,
          headers: { "X-Request-Id": "gw-502-trace" },
        }),
      ),
    );
    await expect(fetchStreams("http://127.0.0.1:8000")).rejects.toMatchObject({
      status: 502,
      traceId: "gw-502-trace",
    });
  });

  it("probeRtsp scales request timeout based on payload.timeout_sec", async () => {
    const abortSpy = vi.spyOn(AbortSignal, "timeout");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            ok: true,
            width: 1920,
            height: 1080,
            fps: 25,
            codec: "h264",
            transport: "tcp",
          }),
          { status: 200 },
        ),
      ),
    );

    await probeRtsp("http://127.0.0.1:8000", {
      rtsp_url: "rtsp://127.0.0.1:8554/cam1",
      timeout_sec: 20,
    });
    expect(abortSpy).toHaveBeenCalledWith(25_000);
  });

  it("downloadBizLogFile uses 120s timeout and defers URL.revokeObjectURL to 5000ms", async () => {
    const abortSpy = vi.spyOn(AbortSignal, "timeout");
    const createObjectURL = vi.fn(() => "blob:mock-biz-log");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", { ...URL, createObjectURL, revokeObjectURL });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("line1\nline2", { status: 200 })),
    );

    await downloadBizLogFile("http://127.0.0.1:8000", "2026-12-12", "jsonl");

    expect(abortSpy).toHaveBeenCalledWith(120_000);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).not.toHaveBeenCalled();

    vi.advanceTimersByTime(4999);
    expect(revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:mock-biz-log");
  });

  it("updateShiftConfigs sends single-encoded JSON payload without double stringify", async () => {
    const items = [
      {
        station_id: "_default",
        shifts: [{ shift_id: "all_day", name: "全天", start_time: "00:00", end_time: "24:00" }],
      },
    ];
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await updateShiftConfigs("http://127.0.0.1:8000", items);
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.method).toBe("PUT");
    expect(JSON.parse(String(init.body))).toEqual({ items });
  });
});
