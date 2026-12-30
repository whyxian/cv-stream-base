import type { VoiceProvider, VoiceSpeakOptions } from "./types";

interface ElectronTtsBridge {
  speak?: (
    text: string,
    opts?: { rate?: number; volume?: number; locale?: string },
  ) => Promise<{ ok: boolean; interrupted?: boolean; error?: string }>;
  stopSpeak?: () => Promise<{ ok: boolean }>;
}

const AUDIO_URL_TIMEOUT_MS = 15_000;
const ALLOWED_AUDIO_PROTOCOLS = new Set(["http:", "https:", "blob:", "data:"]);

/** 浏览器/大屏自动播放策略拦截声音时抛出，用于向 UI 上报“点击解锁声音”横幅。 */
export class VoiceAutoplayBlockedError extends Error {
  constructor(message = "Audio autoplay blocked by browser policy") {
    super(message);
    this.name = "VoiceAutoplayBlockedError";
  }
}

const getDesktopTtsBridge = (): ElectronTtsBridge | undefined =>
  (window as Window & { cvDesktop?: ElectronTtsBridge }).cvDesktop;
const clamp = (val: number, min: number, max: number, fallback: number): number =>
  Number.isFinite(val) ? Math.max(min, Math.min(max, val)) : fallback;
const clearTimer = (id: ReturnType<typeof globalThis.setTimeout> | null): null => {
  if (id !== null) globalThis.clearTimeout(id);
  return null;
};

function createSettler(cleanup: () => void): (cb: () => void) => void {
  let settled = false;
  return (cb) => {
    if (settled) return;
    settled = true;
    cleanup();
    cb();
  };
}

function getAudioContextCtor(): typeof AudioContext | undefined {
  if (typeof window === "undefined") return undefined;
  return (
    window.AudioContext ||
    (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
  );
}

/** 1) 服务端预录/统一 TTS 音频流驱动（后端下发 VoicePayload.audio_url 时优先播放）。 */
export class AudioUrlProvider implements VoiceProvider {
  readonly id = "audio-url" as const;
  private activeAudio: HTMLAudioElement | null = null;
  private activeStop: (() => void) | null = null;

  isSupported(): boolean {
    return typeof Audio !== "undefined";
  }

  speak(_text: string, opts: VoiceSpeakOptions): Promise<void> {
    const url = opts.audioUrl;
    if (!url) return Promise.reject(new Error("audio_url is empty"));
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
      audio.volume = clamp(opts.volume, 0, 1, 1.0);
      audio.playbackRate = clamp(opts.rate, 0.5, 2.0, 1.0);
      this.activeAudio = audio;

      let loadTimer: ReturnType<typeof globalThis.setTimeout> | null = globalThis.setTimeout(() => {
        loadTimer = null;
        audio.pause();
        finish(() => reject(new Error(`Audio playback timed out: ${url}`)));
      }, AUDIO_URL_TIMEOUT_MS);

      const clearLoad = () => {
        loadTimer = clearTimer(loadTimer);
      };
      const finish = createSettler(() => {
        clearLoad();
        audio.onended = audio.onerror = audio.onplaying = audio.oncanplay = null;
        audio.removeAttribute("src");
        audio.load();
        if (this.activeAudio === audio) {
          this.activeAudio = null;
          this.activeStop = null;
        }
      });

      // 主动打断时必须 resolve 当前 Promise，避免 VoiceAnnouncer.drain() 永久挂起死锁
      this.activeStop = () => finish(resolve);
      audio.onplaying = audio.oncanplay = clearLoad;
      audio.onended = () => finish(resolve);
      audio.onerror = () => finish(() => reject(new Error(`Failed to play audio_url: ${url}`)));
      void audio.play().catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "NotAllowedError") {
          finish(() => reject(new VoiceAutoplayBlockedError(err.message)));
          return;
        }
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

/** 2) 浏览器标准 Web Speech API 驱动（Web / Electron 首选，零后端开销、支持中英语音包匹配）。 */
export class WebSpeechProvider implements VoiceProvider {
  readonly id = "web-speech" as const;
  private cachedVoices: SpeechSynthesisVoice[] = [];
  private activeUtterance: SpeechSynthesisUtterance | null = null;
  private activeResolve: (() => void) | null = null;

  constructor() {
    if (!this.isSupported()) return;
    const synth = window.speechSynthesis;
    this.cachedVoices = synth.getVoices();
    synth.addEventListener?.("voiceschanged", () => {
      this.cachedVoices = synth.getVoices();
    });
  }

  isSupported(): boolean {
    return typeof window !== "undefined" && "speechSynthesis" in window;
  }

  speak(text: string, opts: VoiceSpeakOptions): Promise<void> {
    if (!this.isSupported()) return Promise.reject(new Error("Web Speech API unavailable"));
    this.stop();

    return new Promise((resolve, reject) => {
      const synth = window.speechSynthesis;
      synth.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = opts.locale;
      utter.rate = clamp(opts.rate, 0.5, 2.0, 1.0);
      utter.volume = clamp(opts.volume, 0, 1, 1.0);
      // 持有实例引用防止 Chromium 播报途中触发 GC 提前丢弃事件监听
      this.activeUtterance = utter;

      const voices = this.cachedVoices.length > 0 ? this.cachedVoices : synth.getVoices();
      if (this.cachedVoices.length === 0 && voices.length > 0) this.cachedVoices = voices;
      const lower = opts.locale.toLowerCase();
      const matched =
        voices.find((v) => v.lang.toLowerCase() === lower) ??
        voices.find((v) => v.lang.toLowerCase().startsWith(lower.slice(0, 2)));
      if (matched) utter.voice = matched;

      let started = false;
      // Chromium 长句防静默保活：每 10s 轻触发一次 pause/resume
      const keepaliveTimer = globalThis.setInterval(() => {
        if (synth.speaking && !synth.paused) {
          synth.pause();
          synth.resume();
        }
      }, 10_000);
      const guardTimer = globalThis.setTimeout(
        () => {
          synth.cancel();
          finish(
            started ? resolve : () => reject(new Error("WebSpeech did not start within timeout")),
          );
        },
        Math.max(15_000, text.length * 400),
      );

      let onStop: (() => void) | null = null;
      const finish = createSettler(() => {
        globalThis.clearTimeout(guardTimer);
        globalThis.clearInterval(keepaliveTimer);
        utter.onstart = utter.onend = utter.onerror = null;
        if (this.activeUtterance === utter) this.activeUtterance = null;
        if (onStop && this.activeResolve === onStop) this.activeResolve = null;
      });
      onStop = () => finish(resolve);
      this.activeResolve = onStop;

      utter.onstart = () => {
        started = true;
      };
      utter.onend = () => finish(resolve);
      utter.onerror = (ev) => {
        // interrupted / canceled 属于主动打断，按正常结束处理避免误触发降级
        if (ev.error === "interrupted" || ev.error === "canceled") return finish(resolve);
        finish(() => reject(new Error(`WebSpeech error: ${ev.error}`)));
      };
      synth.speak(utter);
    });
  }

  stop(): void {
    if (this.isSupported()) window.speechSynthesis.cancel();
    this.activeResolve?.();
  }
}

/** 3) Electron 主进程系统原生 TTS 兜底驱动（macOS say / Windows SAPI / Linux espeak-ng）。 */
export class ElectronNativeTtsProvider implements VoiceProvider {
  readonly id = "electron-native" as const;
  isSupported(): boolean {
    return typeof getDesktopTtsBridge()?.speak === "function";
  }

  async speak(text: string, opts: VoiceSpeakOptions): Promise<void> {
    const bridge = getDesktopTtsBridge();
    if (!bridge?.speak) throw new Error("Electron native TTS bridge unavailable");
    const res = await bridge.speak(text, {
      rate: opts.rate,
      volume: opts.volume,
      locale: opts.locale,
    });
    if (!res.ok) throw new Error(res.error || "Electron native TTS failed");
  }

  stop(): void {
    void getDesktopTtsBridge()?.stopSpeak?.();
  }
}

/** 4) 极端无任何语音包环境的 Web Audio 战术提示音兜底，确保现场绝不静默漏警。 */
export class BeepFallbackProvider implements VoiceProvider {
  readonly id = "beep-fallback" as const;
  private ctx: AudioContext | null = null;
  private activeOscillators: OscillatorNode[] = [];
  private activeTimer: ReturnType<typeof setTimeout> | null = null;
  private activeResolve: (() => void) | null = null;
  private speakGen = 0;

  isSupported(): boolean {
    return Boolean(getAudioContextCtor());
  }

  async speak(_text: string, opts: VoiceSpeakOptions): Promise<void> {
    const AudioCtx = getAudioContextCtor();
    if (!AudioCtx || opts.volume <= 0) return;

    this.stop();
    const myGen = ++this.speakGen;
    if (!this.ctx || this.ctx.state === "closed") this.ctx = new AudioCtx();
    if (this.ctx.state === "suspended") {
      // 超时保护：防止浏览器自动播放策略挂起 resume() 导致调度队列死锁
      let resumeTimer: ReturnType<typeof globalThis.setTimeout> | null = null;
      try {
        await Promise.race([
          this.ctx.resume().catch(() => {}),
          new Promise<void>((r) => {
            resumeTimer = globalThis.setTimeout(r, 500);
          }),
        ]);
      } finally {
        clearTimer(resumeTimer);
      }
      if (myGen !== this.speakGen) return;
      if ((this.ctx.state as AudioContextState) !== "running") {
        throw new VoiceAutoplayBlockedError("AudioContext remained suspended after resume()");
      }
    }
    if (myGen !== this.speakGen) return;

    const count = opts.priority === "urgent" ? 3 : 2;
    const freq = opts.priority === "urgent" ? 960 : 740;
    const now = this.ctx.currentTime;
    const gainPeak = Math.max(0.01, clamp(opts.volume, 0, 1, 1.0) * 0.25);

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
      const done = () => {
        this.activeTimer = clearTimer(this.activeTimer);
        this.activeResolve = null;
        resolve();
      };
      this.activeResolve = done;
      this.activeTimer = globalThis.setTimeout(done, count * 180 + 80);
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
