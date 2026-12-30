import {
  AudioUrlProvider,
  BeepFallbackProvider,
  ElectronNativeTtsProvider,
  VoiceAutoplayBlockedError,
  WebSpeechProvider,
} from "./providers";
import type { VoicePriority, VoiceProvider, VoiceProviderId, VoiceSpeakOptions } from "./types";

interface QueueItem {
  text: string;
  opts: VoiceSpeakOptions;
  interrupt: boolean;
  streamId: string | null;
  ruleKey: string | null;
}

const PRIORITY_WEIGHT: Record<VoicePriority, number> = {
  low: 0,
  normal: 1,
  high: 2,
  urgent: 3,
};

const MAX_QUEUE_SIZE = 3;

/**
 * 跨客户端统一语音调度引擎：
 * 1) 维护最大长度 3 的优先级队列（超出时淘汰最旧低优先级播报，杜绝过期告警堆积）
 * 2) 支持 urgent / interrupt 立即打断当前播报
 * 3) 内置 dedup_key + cooldown_sec 客户端防轰炸节流
 * 4) 策略链自动降级：audio_url -> Web Speech -> Electron 原生 TTS -> Web Audio Beep
 */
export class VoiceAnnouncer {
  private readonly audioUrlProvider = new AudioUrlProvider();
  private readonly fallbackProviders: VoiceProvider[];
  private readonly queue: QueueItem[] = [];
  private readonly lastSpokenAt = new Map<string, { at: number; ttlMs: number }>();

  private speaking = false;
  private drainGen = 0;
  private activeProvider: VoiceProvider | null = null;
  private activePriority: VoicePriority = "low";
  private activeStreamId: string | null = null;
  private activeRuleKey: string | null = null;
  private autoplayBlocked = false;
  private onStateChange?: (state: {
    speakingText: string | null;
    providerId: VoiceProviderId | null;
    autoplayBlocked?: boolean;
  }) => void;

  constructor(
    onStateChange?: (state: {
      speakingText: string | null;
      providerId: VoiceProviderId | null;
      autoplayBlocked?: boolean;
    }) => void,
  ) {
    this.onStateChange = onStateChange;
    this.fallbackProviders = [
      new WebSpeechProvider(),
      new ElectronNativeTtsProvider(),
      new BeepFallbackProvider(),
    ];
  }

  /** 返回当前环境下探测到的首选可用语音驱动 ID */
  detectPreferredProviderId(): VoiceProviderId {
    const found = this.fallbackProviders.find((p) => p.isSupported());
    return found ? found.id : "beep-fallback";
  }

  enqueue(
    text: string,
    opts: VoiceSpeakOptions,
    meta?: {
      interrupt?: boolean;
      dedupKey?: string | null;
      cooldownSec?: number;
      streamId?: string | null;
      ruleKey?: string | null;
    },
  ): void {
    const cleaned = text.trim();
    if (!cleaned && !opts.audioUrl) return;

    // 1) 客户端防轰炸冷却检查，并清理已过期的冷却记录防止内存泄漏
    const dedupKey = meta?.dedupKey || cleaned || opts.audioUrl || "";
    const cooldownMs = Math.max(0, (meta?.cooldownSec ?? 0) * 1000);
    const now = Date.now();
    for (const [key, entry] of this.lastSpokenAt) {
      if (now - entry.at >= entry.ttlMs) {
        this.lastSpokenAt.delete(key);
      }
    }
    if (cooldownMs > 0 && dedupKey) {
      const prev = this.lastSpokenAt.get(dedupKey);
      if (prev !== undefined && now - prev.at < cooldownMs) {
        return;
      }
    }

    const shouldInterrupt = Boolean(meta?.interrupt || opts.priority === "urgent");
    const item: QueueItem = {
      text: cleaned,
      opts,
      interrupt: shouldInterrupt,
      streamId: meta?.streamId ?? null,
      ruleKey: meta?.ruleKey ?? null,
    };

    // 2) 高优先级打断插队到队首；非打断条目按优先级插入（同优先级保持 FIFO）
    if (shouldInterrupt) {
      if (this.speaking && PRIORITY_WEIGHT[opts.priority] >= PRIORITY_WEIGHT[this.activePriority]) {
        this.activeProvider?.stop();
      }
      this.queue.unshift(item);
    } else {
      let insertIdx = this.queue.length;
      for (let i = 0; i < this.queue.length; i++) {
        if (PRIORITY_WEIGHT[this.queue[i].opts.priority] < PRIORITY_WEIGHT[opts.priority]) {
          insertIdx = i;
          break;
        }
      }
      this.queue.splice(insertIdx, 0, item);
    }

    // 3) 队列上限保护：超出 MAX_QUEUE_SIZE 时淘汰最旧的低优先级条目（打断插队到队首的条目绝不自淘汰）
    let wasDropped = false;
    while (this.queue.length > MAX_QUEUE_SIZE) {
      const startIdx = shouldInterrupt ? 1 : 0;
      let dropIdx = startIdx;
      for (let i = startIdx + 1; i < this.queue.length; i++) {
        if (
          PRIORITY_WEIGHT[this.queue[i].opts.priority] <
          PRIORITY_WEIGHT[this.queue[dropIdx].opts.priority]
        ) {
          dropIdx = i;
        }
      }
      const [dropped] = this.queue.splice(dropIdx, 1);
      if (dropped === item) {
        wasDropped = true;
      }
    }

    if (!wasDropped && cooldownMs > 0 && dedupKey) {
      this.lastSpokenAt.set(dedupKey, { at: now, ttlMs: cooldownMs });
    }

    if (!this.speaking) {
      void this.drain();
    }
  }

  stopStream(streamId: string): void {
    for (let i = this.queue.length - 1; i >= 0; i--) {
      if (this.queue[i].streamId === streamId) {
        this.queue.splice(i, 1);
      }
    }
    if (this.speaking && this.activeStreamId === streamId) {
      this.activeProvider?.stop();
    }
  }

  stopRuleKey(ruleKey: string): void {
    for (let i = this.queue.length - 1; i >= 0; i--) {
      if (this.queue[i].ruleKey === ruleKey) {
        this.queue.splice(i, 1);
      }
    }
    if (this.speaking && this.activeRuleKey === ruleKey) {
      this.activeProvider?.stop();
    }
  }

  stopAll(): void {
    this.drainGen += 1;
    this.queue.length = 0;
    this.activeProvider?.stop();
    this.activeProvider = null;
    this.activeStreamId = null;
    this.activeRuleKey = null;
    this.speaking = false;
    this.onStateChange?.({ speakingText: null, providerId: this.detectPreferredProviderId() });
  }

  private async drain(): Promise<void> {
    if (this.speaking) return;
    this.speaking = true;
    const myGen = ++this.drainGen;

    try {
      while (this.queue.length > 0 && myGen === this.drainGen) {
        const next = this.queue.shift();
        if (!next) continue;
        this.activePriority = next.opts.priority;
        this.activeStreamId = next.streamId;
        this.activeRuleKey = next.ruleKey;
        await this.speakWithFallback(next, myGen);
      }
    } finally {
      if (myGen === this.drainGen) {
        this.speaking = false;
        this.activeProvider = null;
        this.activeStreamId = null;
        this.activeRuleKey = null;
        this.onStateChange?.({ speakingText: null, providerId: this.detectPreferredProviderId() });
      }
    }
  }

  private async speakWithFallback(item: QueueItem, myGen: number): Promise<void> {
    const candidates: VoiceProvider[] = [];
    if (item.opts.audioUrl && this.audioUrlProvider.isSupported()) {
      candidates.push(this.audioUrlProvider);
    }
    for (const provider of this.fallbackProviders) {
      if (provider.isSupported()) {
        candidates.push(provider);
      }
    }

    let sawAutoplayBlocked = false;
    for (const provider of candidates) {
      if (myGen !== this.drainGen) return;
      this.activeProvider = provider;
      this.onStateChange?.({ speakingText: item.text, providerId: provider.id });
      try {
        await provider.speak(item.text, item.opts);
        if (myGen === this.drainGen && this.autoplayBlocked) {
          this.autoplayBlocked = false;
          this.onStateChange?.({
            speakingText: item.text,
            providerId: provider.id,
            autoplayBlocked: false,
          });
        }
        return;
      } catch (err) {
        if (myGen !== this.drainGen) return;
        if (err instanceof VoiceAutoplayBlockedError) {
          sawAutoplayBlocked = true;
        }
        // 当前驱动播放失败（如缺少系统语音包或被限制），自动尝试下一个降级驱动
      }
    }
    if (sawAutoplayBlocked && myGen === this.drainGen) {
      this.autoplayBlocked = true;
      this.onStateChange?.({
        speakingText: null,
        providerId: this.detectPreferredProviderId(),
        autoplayBlocked: true,
      });
    }
  }
}
