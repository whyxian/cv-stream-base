import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AudioUrlProvider } from "../providers";
import { VoiceAnnouncer } from "../VoiceAnnouncer";

class MockAudio {
  volume = 1;
  playbackRate = 1;
  currentTime = 0;
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readonly src: string;
  static instances: MockAudio[] = [];

  constructor(src: string) {
    this.src = src;
    MockAudio.instances.push(this);
  }

  play(): Promise<void> {
    return Promise.resolve();
  }

  pause(): void {
    // pause() does not fire onended in real browsers
  }
}

describe("AudioUrlProvider & VoiceAnnouncer", () => {
  const originalAudio = globalThis.Audio;

  beforeEach(() => {
    MockAudio.instances = [];
    vi.stubGlobal("Audio", MockAudio);
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.stubGlobal("Audio", originalAudio);
    vi.restoreAllMocks();
  });

  it("resolves active speak() promise when AudioUrlProvider.stop() is called", async () => {
    const provider = new AudioUrlProvider();
    let resolved = false;

    const speakPromise = provider
      .speak("alert", {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/a.mp3",
      })
      .then(() => {
        resolved = true;
      });

    await Promise.resolve();
    expect(resolved).toBe(false);

    provider.stop();
    await speakPromise;
    expect(resolved).toBe(true);
  });

  it("does not deadlock VoiceAnnouncer.drain() when interrupting an active AudioUrlProvider", async () => {
    const states: Array<string | null> = [];
    const announcer = new VoiceAnnouncer((state) => {
      states.push(state.speakingText);
    });

    announcer.enqueue(
      "first-audio",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/1.mp3",
      },
      { cooldownSec: 0 },
    );

    await Promise.resolve();
    expect(MockAudio.instances).toHaveLength(1);

    announcer.enqueue(
      "urgent-audio",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "urgent",
        audioUrl: "https://example.com/2.mp3",
      },
      { interrupt: true, cooldownSec: 0 },
    );

    await Promise.resolve();
    await Promise.resolve();
    expect(MockAudio.instances).toHaveLength(2);
    expect(MockAudio.instances[1].src).toBe("https://example.com/2.mp3");

    MockAudio.instances[1].onended?.();
    await Promise.resolve();
    await Promise.resolve();
    expect(states[states.length - 1]).toBeNull();
  });

  it("prunes expired cooldown entries in lastSpokenAt", () => {
    const announcer = new VoiceAnnouncer();
    const internal = announcer as unknown as { lastSpokenAt: Map<string, unknown> };

    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    announcer.enqueue(
      "expired-alert",
      { locale: "zh-CN", rate: 1, volume: 1, priority: "normal" },
      { dedupKey: "k1", cooldownSec: 5 },
    );
    expect(internal.lastSpokenAt.size).toBe(1);

    // Advance past 5s cooldown
    vi.advanceTimersByTime(6000);
    announcer.enqueue(
      "fresh-alert",
      { locale: "zh-CN", rate: 1, volume: 1, priority: "normal" },
      { dedupKey: "k2", cooldownSec: 5 },
    );

    expect(internal.lastSpokenAt.has("k1")).toBe(false);
    expect(internal.lastSpokenAt.has("k2")).toBe(true);
    announcer.stopAll();
  });

  it("rejects unsupported audio_url protocols", async () => {
    const provider = new AudioUrlProvider();
    await expect(
      provider.speak("bad", {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "file:///etc/passwd",
      }),
    ).rejects.toThrow("Unsupported audio_url protocol");
  });

  it("does not let previous drain() finally clobber a new drain() after stopAll()", async () => {
    const states: Array<string | null> = [];
    const announcer = new VoiceAnnouncer((state) => {
      states.push(state.speakingText);
    });

    announcer.enqueue(
      "first-audio",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/1.mp3",
      },
      { cooldownSec: 0 },
    );

    await Promise.resolve();
    expect(MockAudio.instances).toHaveLength(1);

    announcer.stopAll();
    announcer.enqueue(
      "second-audio",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/2.mp3",
      },
      { cooldownSec: 0 },
    );

    await Promise.resolve();
    await Promise.resolve();
    expect(states[states.length - 1]).toBe("second-audio");

    MockAudio.instances[1].onended?.();
    await Promise.resolve();
    await Promise.resolve();
    expect(states[states.length - 1]).toBeNull();
  });

  it("does not record cooldown when a low-priority item is dropped from full queue", () => {
    const announcer = new VoiceAnnouncer();
    const internal = announcer as unknown as { lastSpokenAt: Map<string, unknown> };

    for (let i = 0; i < 4; i++) {
      announcer.enqueue(
        `high-${i}`,
        {
          locale: "zh-CN",
          rate: 1,
          volume: 1,
          priority: "high",
          audioUrl: `https://example.com/h${i}.mp3`,
        },
        { dedupKey: `h-${i}`, cooldownSec: 10 },
      );
    }

    announcer.enqueue(
      "dropped-low",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "low",
        audioUrl: "https://example.com/low.mp3",
      },
      { dedupKey: "low-key", cooldownSec: 10 },
    );

    expect(internal.lastSpokenAt.has("low-key")).toBe(false);
    announcer.stopAll();
  });
});
