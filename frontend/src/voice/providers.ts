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
    this.stop();
    return new Promise((resolve, reject) => {
      const audio = new Audio(url);
      audio.volume = Math.max(0, Math.min(1, opts.volume));
      audio.playbackRate = Math.max(0.5, Math.min(2.0, opts.rate));
      this.activeAudio = audio;

      let settled = false;
      const cleanup = () => {
        audio.onended = null;
        audio.onerror = null;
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

    return new Promise((resolve, reject) => {
      const synth = window.speechSynthesis;
      synth.cancel();

      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = opts.locale;
      utter.rate = Math.max(0.5, Math.min(2.0, opts.rate));
      utter.volume = Math.max(0, Math.min(1, opts.volume));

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

      // 保护定时器：防止某些 Chromium 版本偶发不触发 onend 导致队列永久卡死
      const guardTimer = window.setTimeout(() => {
        resolve();
      }, 12000);

      utter.onend = () => {
        window.clearTimeout(guardTimer);
        resolve();
      };
      utter.onerror = (ev) => {
        window.clearTimeout(guardTimer);
        // interrupted / canceled 属于主动打断，按正常结束处理避免误触发降级
        if (ev.error === "interrupted" || ev.error === "canceled") {
          resolve();
          return;
        }
        reject(new Error(`WebSpeech error: ${ev.error}`));
      };

      synth.speak(utter);
    });
  }

  stop(): void {
    if (this.isSupported()) {
      window.speechSynthesis.cancel();
    }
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
    const AudioCtx =
      window.AudioContext ||
      (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;

    if (!this.ctx) {
      this.ctx = new AudioCtx();
    }
    if (this.ctx.state === "suspended") {
      await this.ctx.resume();
    }

    const count = opts.priority === "urgent" ? 3 : 2;
    const freq = opts.priority === "urgent" ? 960 : 740;
    const now = this.ctx.currentTime;

    for (let i = 0; i < count; i++) {
      const osc = this.ctx.createOscillator();
      const gain = this.ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      const start = now + i * 0.18;
      gain.gain.setValueAtTime(Math.max(0.05, opts.volume * 0.25), start);
      gain.gain.exponentialRampToValueAtTime(0.001, start + 0.12);
      osc.connect(gain);
      gain.connect(this.ctx.destination);
      osc.start(start);
      osc.stop(start + 0.13);
    }

    await new Promise((r) => window.setTimeout(r, count * 180 + 80));
  }

  stop(): void {
    // 短提示音自动衰减结束
  }
}
