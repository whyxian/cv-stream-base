import type { VoiceProvider, VoiceSpeakOptions } from "./types";

interface ElectronTtsBridge {
  speak?: (
    text: string,
    opts?: { rate?: number; volume?: number; locale?: string },
  ) => Promise<{ ok: boolean; interrupted?: boolean; error?: string }>;
  stopSpeak?: () => Promise<{ ok: boolean }>;
}

function getDesktopTtsBridge(): ElectronTtsBridge | undefined {
  return (window as Window & { cvDesktop?: ElectronTtsBridge }).cvDesktop;
}

/**
 * 1) 服务端预录/统一 TTS 音频流驱动：
 * 当后端在 VoicePayload.audio_url 中显式下发音频地址时优先播放，便于未来接入统一神经网络语音或现场录音文件。
 */
const AUDIO_URL_TIMEOUT_MS = 15_000;
const ALLOWED_AUDIO_PROTOCOLS = new Set(["http:", "https:", "blob:", "data:"]);

export class AudioUrlProvider implements VoiceProvider {
  readonly id = "audio-url" as const;
  private activeAudio: HTMLAudioElement | null = null;
  private activeStop: (() => void) | null = null;

  isSupported(): boolean {
    return typeof Audio !== "undefined";
  }

  speak(_text: string, opts: VoiceSpeakOptions): Promise<void> {
    const url = opts.audioUrl;
    if (!url) {
      return Promise.reject(new Error("audio_url is empty"));
    }
    let parsed: URL;
    try {
      const base =
        typeof window !== "undefined" && window.location?.href
          ? window.location.href
          : "http://localhost";
      parsed = new URL(url, base);
    } catch {
      return Promise.reject(new Error("Invalid audio_url"));
    }
    if (!ALLOWED_AUDIO_PROTOCOLS.has(parsed.protocol)) {
      return Promise.reject(new Error(`Unsupported audio_url protocol: ${parsed.protocol}`));
    }

    this.stop();
    return new Promise((resolve, reject) => {
      const audio = new Audio(parsed.toString());
      audio.volume = Number.isFinite(opts.volume) ? Math.max(0, Math.min(1, opts.volume)) : 1.0;
      audio.playbackRate = Number.isFinite(opts.rate)
        ? Math.max(0.5, Math.min(2.0, opts.rate))
        : 1.0;
      this.activeAudio = audio;

      let settled = false;
      let loadTimer: ReturnType<typeof globalThis.setTimeout> | null = globalThis.setTimeout(() => {
        loadTimer = null;
        audio.pause();
        finish(() => reject(new Error(`Audio playback timed out: ${url}`)));
      }, AUDIO_URL_TIMEOUT_MS);

      const clearLoadTimer = () => {
        if (loadTimer !== null) {
          globalThis.clearTimeout(loadTimer);
          loadTimer = null;
        }
      };

      const cleanup = () => {
        clearLoadTimer();
        audio.onended = null;
        audio.onerror = null;
        audio.onplaying = null;
        audio.oncanplay = null;
        audio.removeAttribute("src");
        audio.load();
        if (this.activeAudio === audio) {
          this.activeAudio = null;
          this.activeStop = null;
        }
      };
      const finish = (cb: () => void) => {
        if (settled) return;
        settled = true;
        cleanup();
        cb();
      };

      // 主动打断时必须 resolve 当前 Promise，避免 VoiceAnnouncer.drain() 永久挂起死锁
      this.activeStop = () => {
        finish(resolve);
      };

      audio.onplaying = clearLoadTimer;
      audio.oncanplay = clearLoadTimer;
      audio.onended = () => {
        finish(resolve);
      };
      audio.onerror = () => {
        finish(() => reject(new Error(`Failed to play audio_url: ${url}`)));
      };
      void audio.play().catch((err) => {
        finish(() => reject(err));
      });
    });
  }

  stop(): void {
    if (this.activeAudio) {
      this.activeAudio.pause();
      this.activeAudio.currentTime = 0;
    }
    this.activeStop?.();
  }
}

/**
 * 2) 浏览器标准 Web Speech API 驱动（Web / Electron 首选，零后端开销、支持中英语音包匹配）。
 */
export class WebSpeechProvider implements VoiceProvider {
  readonly id = "web-speech" as const;
  private cachedVoices: SpeechSynthesisVoice[] = [];
  private activeUtterance: SpeechSynthesisUtterance | null = null;
  private activeResolve: (() => void) | null = null;

  constructor() {
    if (this.isSupported()) {
      const synth = window.speechSynthesis;
      this.cachedVoices = synth.getVoices();
      if (typeof synth.addEventListener === "function") {
        synth.addEventListener("voiceschanged", () => {
          this.cachedVoices = synth.getVoices();
        });
      }
    }
  }

  isSupported(): boolean {
    return typeof window !== "undefined" && "speechSynthesis" in window;
  }

  speak(text: string, opts: VoiceSpeakOptions): Promise<void> {
    if (!this.isSupported()) {
      return Promise.reject(new Error("Web Speech API unavailable"));
    }
    this.stop();

    return new Promise((resolve, reject) => {
      const synth = window.speechSynthesis;
      synth.cancel();

      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = opts.locale;
      utter.rate = Math.max(0.5, Math.min(2.0, opts.rate));
      utter.volume = Math.max(0, Math.min(1, opts.volume));
      // 持有实例引用防止 Chromium 播报途中触发 GC 提前丢弃事件监听
      this.activeUtterance = utter;

      // 按当前语言尽量匹配对应语音包（如 zh-CN / en-US）
      const voices = this.cachedVoices.length > 0 ? this.cachedVoices : synth.getVoices();
      if (this.cachedVoices.length === 0 && voices.length > 0) {
        this.cachedVoices = voices;
      }
      const langPrefix = opts.locale.toLowerCase().slice(0, 2);
      const matched =
        voices.find((v) => v.lang.toLowerCase() === opts.locale.toLowerCase()) ??
        voices.find((v) => v.lang.toLowerCase().startsWith(langPrefix));
      if (matched) {
        utter.voice = matched;
      }

      let settled = false;
      let started = false;
      // Chromium 长句防静默保活：每 10s 轻触发一次 pause/resume
      const keepaliveTimer = globalThis.setInterval(() => {
        if (synth.speaking && !synth.paused) {
          synth.pause();
          synth.resume();
        }
      }, 10_000);

      // 保护定时器：按文本长度动态缩放超时，若从未触发 onstart 则 reject 以便触发原生 TTS / 提示音降级
      const guardTimeoutMs = Math.max(15_000, text.length * 400);
      const guardTimer = globalThis.setTimeout(() => {
        synth.cancel();
        if (!started) {
          finish(() => reject(new Error("WebSpeech did not start within timeout")));
        } else {
          finish(resolve);
        }
      }, guardTimeoutMs);

      const cleanup = () => {
        globalThis.clearTimeout(guardTimer);
        globalThis.clearInterval(keepaliveTimer);
        utter.onstart = null;
        utter.onend = null;
        utter.onerror = null;
        if (this.activeUtterance === utter) {
          this.activeUtterance = null;
        }
        if (this.activeResolve === onStop) {
          this.activeResolve = null;
        }
      };

      const finish = (cb: () => void) => {
        if (settled) return;
        settled = true;
        cleanup();
        cb();
      };

      const onStop = () => {
        finish(resolve);
      };
      this.activeResolve = onStop;

      utter.onstart = () => {
        started = true;
      };
      utter.onend = () => {
        finish(resolve);
      };
      utter.onerror = (ev) => {
        // interrupted / canceled 属于主动打断，按正常结束处理避免误触发降级
        if (ev.error === "interrupted" || ev.error === "canceled") {
          finish(resolve);
          return;
        }
        finish(() => reject(new Error(`WebSpeech error: ${ev.error}`)));
      };

      synth.speak(utter);
    });
  }

  stop(): void {
    if (this.isSupported()) {
      window.speechSynthesis.cancel();
    }
    this.activeResolve?.();
  }
}

/**
 * 3) Electron 主进程系统原生 TTS 兜底驱动（macOS say / Windows SAPI / Linux espeak-ng）。
 */
export class ElectronNativeTtsProvider implements VoiceProvider {
  readonly id = "electron-native" as const;

  isSupported(): boolean {
    return typeof getDesktopTtsBridge()?.speak === "function";
  }

  async speak(text: string, opts: VoiceSpeakOptions): Promise<void> {
    const bridge = getDesktopTtsBridge();
    if (!bridge?.speak) {
      throw new Error("Electron native TTS bridge unavailable");
    }
    const res = await bridge.speak(text, {
      rate: opts.rate,
      volume: opts.volume,
      locale: opts.locale,
    });
    if (!res.ok) {
      throw new Error(res.error || "Electron native TTS failed");
    }
  }

  stop(): void {
    const bridge = getDesktopTtsBridge();
    if (bridge?.stopSpeak) {
      void bridge.stopSpeak();
    }
  }
}

/**
 * 4) 极端无任何语音包环境的 Web Audio 战术提示音兜底，确保现场绝不静默漏警。
 */
export class BeepFallbackProvider implements VoiceProvider {
  readonly id = "beep-fallback" as const;
  private ctx: AudioContext | null = null;
  private activeOscillators: OscillatorNode[] = [];
  private activeTimer: ReturnType<typeof setTimeout> | null = null;
  private activeResolve: (() => void) | null = null;
  private speakGen = 0;

  isSupported(): boolean {
    return (
      typeof window !== "undefined" &&
      (typeof AudioContext !== "undefined" ||
        typeof (window as Window & { webkitAudioContext?: typeof AudioContext })
          .webkitAudioContext !== "undefined")
    );
  }

  async speak(_text: string, opts: VoiceSpeakOptions): Promise<void> {
    if (!this.isSupported()) return;
    if (opts.volume <= 0) return;
    const AudioCtx =
      window.AudioContext ||
      (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;

    this.stop();
    const myGen = ++this.speakGen;

    if (!this.ctx || this.ctx.state === "closed") {
      this.ctx = new AudioCtx();
    }
    if (this.ctx.state === "suspended") {
      // 超时保护：防止浏览器自动播放策略挂起 resume() 导致调度队列死锁，并在提前 settle 时清理定时器
      let resumeTimer: ReturnType<typeof globalThis.setTimeout> | null = null;
      try {
        await Promise.race([
          this.ctx.resume().catch(() => {}),
          new Promise<void>((r) => {
            resumeTimer = globalThis.setTimeout(r, 500);
          }),
        ]);
      } finally {
        if (resumeTimer !== null) {
          globalThis.clearTimeout(resumeTimer);
          resumeTimer = null;
        }
      }
      if (myGen !== this.speakGen) return;
      if ((this.ctx.state as AudioContextState) !== "running") return;
    }
    if (myGen !== this.speakGen) return;

    const count = opts.priority === "urgent" ? 3 : 2;
    const freq = opts.priority === "urgent" ? 960 : 740;
    const now = this.ctx.currentTime;
    const gainPeak = Math.max(0.01, Math.min(1, opts.volume) * 0.25);

    for (let i = 0; i < count; i++) {
      const osc = this.ctx.createOscillator();
      const gain = this.ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      const start = now + i * 0.18;
      gain.gain.setValueAtTime(gainPeak, start);
      gain.gain.exponentialRampToValueAtTime(0.001, start + 0.12);
      osc.connect(gain);
      gain.connect(this.ctx.destination);
      osc.onended = () => {
        try {
          osc.disconnect();
          gain.disconnect();
        } catch {
          // 忽略已断开节点
        }
        this.activeOscillators = this.activeOscillators.filter((item) => item !== osc);
      };
      osc.start(start);
      osc.stop(start + 0.13);
      this.activeOscillators.push(osc);
    }

    await new Promise<void>((resolve) => {
      this.activeResolve = () => {
        if (this.activeTimer !== null) {
          globalThis.clearTimeout(this.activeTimer);
          this.activeTimer = null;
        }
        this.activeResolve = null;
        resolve();
      };
      this.activeTimer = globalThis.setTimeout(
        () => {
          this.activeTimer = null;
          this.activeResolve = null;
          resolve();
        },
        count * 180 + 80,
      );
    });
  }

  stop(): void {
    this.speakGen += 1;
    for (const osc of this.activeOscillators) {
      try {
        osc.stop();
        osc.disconnect();
      } catch {
        // 忽略已停止的振荡器
      }
    }
    this.activeOscillators = [];
    this.activeResolve?.();
  }
}
