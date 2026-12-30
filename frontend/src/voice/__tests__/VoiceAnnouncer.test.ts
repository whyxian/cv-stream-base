import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AudioUrlProvider, BeepFallbackProvider, WebSpeechProvider } from "../providers";
import { VoiceAnnouncer } from "../VoiceAnnouncer";

class MockAudio {
  volume = 1;
  playbackRate = 1;
  currentTime = 0;
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onplaying: (() => void) | null = null;
  oncanplay: (() => void) | null = null;
  src: string;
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

  removeAttribute(name: string): void {
    if (name === "src") {
      this.src = "";
    }
  }

  load(): void {}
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

    await vi.advanceTimersByTimeAsync(0);
    expect(resolved).toBe(false);

    provider.stop();
    await speakPromise;
    expect(resolved).toBe(true);
  });

  it("does not abort AudioUrlProvider clips longer than 15s once playback starts", async () => {
    const provider = new AudioUrlProvider();
    let settled = false;

    const speakPromise = provider
      .speak("long-clip", {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/long.mp3",
      })
      .then(() => {
        settled = true;
      });

    const audio = MockAudio.instances[0];
    audio.onplaying?.();
    await vi.advanceTimersByTimeAsync(25_000);
    expect(settled).toBe(false);

    audio.onended?.();
    await speakPromise;
    expect(settled).toBe(true);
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

    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(1));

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

    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(2));
    expect(MockAudio.instances[1].src).toBe("https://example.com/2.mp3");

    MockAudio.instances[1].onended?.();
    await vi.waitFor(() => expect(states[states.length - 1]).toBeNull());
  });

  it("prunes expired cooldown entries and allows speaking again after cooldown", async () => {
    const spoken: string[] = [];
    const announcer = new VoiceAnnouncer((state) => {
      if (state.speakingText) spoken.push(state.speakingText);
    });

    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    announcer.enqueue(
      "expired-alert",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/1.mp3",
      },
      { dedupKey: "k1", cooldownSec: 5 },
    );
    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(1));
    MockAudio.instances[0].onended?.();
    await vi.advanceTimersByTimeAsync(0);

    // Within 5s cooldown -> deduplicated
    announcer.enqueue(
      "expired-alert",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/1.mp3",
      },
      { dedupKey: "k1", cooldownSec: 5 },
    );
    expect(MockAudio.instances).toHaveLength(1);

    // Advance past 5s cooldown -> allowed again
    vi.advanceTimersByTime(6000);
    announcer.enqueue(
      "expired-alert-again",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/2.mp3",
      },
      { dedupKey: "k1", cooldownSec: 5 },
    );
    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(2));
    expect(spoken).toContain("expired-alert-again");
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

    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(1));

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

    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(2));
    expect(states[states.length - 1]).toBe("second-audio");

    MockAudio.instances[1].onended?.();
    await vi.waitFor(() => expect(states[states.length - 1]).toBeNull());
  });

  it("does not record cooldown when a low-priority item is dropped from full queue", async () => {
    const announcer = new VoiceAnnouncer();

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

    // Clear queue and re-enqueue with same dedupKey; since it was dropped, cooldown must not block it
    announcer.stopAll();
    announcer.enqueue(
      "retried-low",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "low",
        audioUrl: "https://example.com/low-retry.mp3",
      },
      { dedupKey: "low-key", cooldownSec: 10 },
    );

    await vi.waitFor(() =>
      expect(MockAudio.instances.some((a) => a.src === "https://example.com/low-retry.mp3")).toBe(
        true,
      ),
    );
    announcer.stopAll();
  });

  it("never evicts newly unshifted urgent item at index 0 on queue overflow", async () => {
    const spoken: string[] = [];
    const announcer = new VoiceAnnouncer((state) => {
      if (state.speakingText) spoken.push(state.speakingText);
    });

    // Active item
    announcer.enqueue(
      "active-normal",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/active.mp3",
      },
      { cooldownSec: 0 },
    );
    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(1));

    // Fill queue with 3 urgent items
    for (let i = 0; i < 3; i++) {
      announcer.enqueue(
        `queued-urgent-${i}`,
        {
          locale: "zh-CN",
          rate: 1,
          volume: 1,
          priority: "urgent",
          audioUrl: `https://example.com/qu${i}.mp3`,
        },
        { cooldownSec: 0 },
      );
    }

    // New urgent interrupt must stay at index 0 and be spoken next
    announcer.enqueue(
      "newest-urgent",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "urgent",
        audioUrl: "https://example.com/newest-urgent.mp3",
      },
      { interrupt: true, cooldownSec: 0 },
    );

    await vi.waitFor(() =>
      expect(
        MockAudio.instances.some((a) => a.src === "https://example.com/newest-urgent.mp3"),
      ).toBe(true),
    );
    expect(spoken).toContain("newest-urgent");
    announcer.stopAll();
  });

  it("rejects WebSpeechProvider when onstart never fires so fallback provider runs", async () => {
    const synthMock = {
      speaking: false,
      paused: false,
      getVoices: () => [],
      cancel: vi.fn(),
      pause: vi.fn(),
      resume: vi.fn(),
      speak: vi.fn(),
      addEventListener: vi.fn(),
    };
    const originalSynth = window.speechSynthesis;
    const originalUtterance = globalThis.SpeechSynthesisUtterance;
    vi.stubGlobal(
      "SpeechSynthesisUtterance",
      class {
        text: string;
        lang = "";
        rate = 1;
        volume = 1;
        voice: unknown = null;
        onstart: (() => void) | null = null;
        onend: (() => void) | null = null;
        onerror: ((ev: { error: string }) => void) | null = null;
        constructor(text: string) {
          this.text = text;
        }
      },
    );
    Object.defineProperty(window, "speechSynthesis", {
      value: synthMock,
      configurable: true,
    });

    try {
      const provider = new WebSpeechProvider();
      const promise = provider.speak("hello", {
        locale: "en-US",
        rate: 1,
        volume: 1,
        priority: "normal",
      });
      const caught = promise.catch((err: unknown) => err);
      await vi.advanceTimersByTimeAsync(15_000);
      const err = await caught;
      expect(err).toBeInstanceOf(Error);
      expect(synthMock.cancel).toHaveBeenCalled();
    } finally {
      if (originalSynth === undefined) {
        delete (window as { speechSynthesis?: unknown }).speechSynthesis;
      } else {
        Object.defineProperty(window, "speechSynthesis", {
          value: originalSynth,
          configurable: true,
        });
      }
      vi.stubGlobal("SpeechSynthesisUtterance", originalUtterance);
    }
  });

  it("guards BeepFallbackProvider against stop() during await ctx.resume()", async () => {
    let resolveResume!: () => void;
    const createOscillator = vi.fn();
    class MockAudioContext {
      state: AudioContextState = "suspended";
      currentTime = 0;
      destination = {};
      resume = vi.fn(
        () =>
          new Promise<void>((resolve) => {
            resolveResume = () => {
              this.state = "running";
              resolve();
            };
          }),
      );
      createOscillator = createOscillator;
      createGain = vi.fn();
    }
    const originalAudioCtx = window.AudioContext;
    vi.stubGlobal("AudioContext", MockAudioContext);

    try {
      const provider = new BeepFallbackProvider();
      const speakPromise = provider.speak("beep", {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
      });
      await vi.advanceTimersByTimeAsync(0);
      provider.stop();
      resolveResume();
      await speakPromise;
      expect(createOscillator).not.toHaveBeenCalled();
    } finally {
      vi.stubGlobal("AudioContext", originalAudioCtx);
    }
  });

  it("stopRuleKey interrupts active clip and removes queued items matching ruleKey only", async () => {
    const spoken: string[] = [];
    const announcer = new VoiceAnnouncer((state) => {
      if (state.speakingText) spoken.push(state.speakingText);
    });

    announcer.enqueue(
      "multi-1",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/1.mp3",
      },
      { cooldownSec: 0, ruleKey: "multi:m1" },
    );
    announcer.enqueue(
      "multi-2",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/2.mp3",
      },
      { cooldownSec: 0, ruleKey: "multi:m1" },
    );
    announcer.enqueue(
      "single-keep",
      {
        locale: "zh-CN",
        rate: 1,
        volume: 1,
        priority: "normal",
        audioUrl: "https://example.com/3.mp3",
      },
      { cooldownSec: 0, ruleKey: "single:cam_01:r1" },
    );

    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(1));
    expect(MockAudio.instances[0].src).toBe("https://example.com/1.mp3");

    announcer.stopRuleKey("multi:m1");
    await vi.waitFor(() => expect(MockAudio.instances).toHaveLength(2));

    // multi-2 应被从队列剔除，直接播报 single-keep
    expect(MockAudio.instances).toHaveLength(2);
    expect(MockAudio.instances[1].src).toBe("https://example.com/3.mp3");
    MockAudio.instances[1].onended?.();
    await vi.waitFor(() => expect(spoken).toEqual(["multi-1", "single-keep"]));
  });

  it("reports autoplayBlocked=true when BeepFallbackProvider AudioContext remains suspended", async () => {
    const blockedFlags: Array<boolean | undefined> = [];
    class SuspendedAudioContext {
      state: AudioContextState = "suspended";
      currentTime = 0;
      destination = {};
      resume = vi.fn(() => Promise.resolve());
      createOscillator = vi.fn();
      createGain = vi.fn();
    }
    const originalAudioCtx = window.AudioContext;
    vi.stubGlobal("AudioContext", SuspendedAudioContext);

    try {
      const announcer = new VoiceAnnouncer((state) => {
        blockedFlags.push(state.autoplayBlocked);
      });
      announcer.enqueue(
        "blocked-alert",
        { locale: "zh-CN", rate: 1, volume: 1, priority: "normal" },
        { cooldownSec: 0 },
      );
      await vi.advanceTimersByTimeAsync(600);
      await vi.waitFor(() => expect(blockedFlags).toContain(true));
    } finally {
      vi.stubGlobal("AudioContext", originalAudioCtx);
    }
  });
});
