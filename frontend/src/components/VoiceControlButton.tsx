import clsx from "clsx";
import { Play, Square, Volume2, VolumeX } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useI18n } from "../i18n";
import { useVoiceStore } from "../stores/useVoiceStore";
import { Tooltip } from "./Tooltip";

const PROVIDER_LABELS: Record<string, string> = {
  "web-speech": "WEB SPEECH",
  "electron-native": "ELECTRON NATIVE",
  "audio-url": "AUDIO STREAM",
  "beep-fallback": "BEEP FALLBACK",
};

/**
 * 顶栏语音播报控制按钮与弹出设置面板（Palantir Gotham 暗色战术风）：
 * 支持一键开关、音量/语速微调、播报范围（全部 / 仅当前焦点）、当前驱动显示与即时测试播报。
 */
export function VoiceControlButton() {
  const { t } = useI18n();
  const enabled = useVoiceStore((s) => s.enabled);
  const volume = useVoiceStore((s) => s.volume);
  const rate = useVoiceStore((s) => s.rate);
  const scope = useVoiceStore((s) => s.scope);
  const activeProviderId = useVoiceStore((s) => s.activeProviderId);
  const speakingText = useVoiceStore((s) => s.speakingText);
  const setEnabled = useVoiceStore((s) => s.setEnabled);
  const setVolume = useVoiceStore((s) => s.setVolume);
  const setRate = useVoiceStore((s) => s.setRate);
  const setScope = useVoiceStore((s) => s.setScope);
  const testSpeak = useVoiceStore((s) => s.testSpeak);
  const stopAll = useVoiceStore((s) => s.stopAll);

  const [open, setOpen] = useState(false);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  // 点击弹出层外部或按 Esc 自动收起面板
  useEffect(() => {
    if (!open) return;
    const onMouseDown = (e: MouseEvent) => {
      if (popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const tooltipText = enabled ? t("ui.voice.tooltip_on") : t("ui.voice.tooltip_off");

  return (
    <div ref={popoverRef} className="relative inline-flex items-center">
      <Tooltip label={tooltipText}>
        <button
          type="button"
          aria-label={tooltipText}
          onClick={() => setOpen((v) => !v)}
          className={clsx(
            "relative inline-flex h-7 w-7 items-center justify-center rounded-[4px] border transition-colors",
            open
              ? "border-white bg-white/10 text-white"
              : enabled
                ? "border-[#2b5945] bg-[#2b5945]/20 text-[#9ad9bc] hover:border-[#3d8b68] hover:text-white"
                : "border-[#aaaaaa]/30 text-[#767676] hover:border-white hover:text-white",
          )}
        >
          {enabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
          {speakingText && enabled && (
            <span className="absolute -right-0.5 -top-0.5 flex h-2 w-2">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[#3d8b68] opacity-75" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-[#3d8b68]" />
            </span>
          )}
        </button>
      </Tooltip>

      {open && (
        <div className="absolute right-0 top-full z-40 mt-2 w-72 rounded-[2px] border border-[#aaaaaa]/40 bg-[#1e2124] p-3.5 text-xs shadow-[0_4px_12px_rgba(0,0,0,0.55)]">
          <div className="mb-3 flex items-center justify-between border-b border-[#aaaaaa]/20 pb-2">
            <span className="font-semibold text-white">{t("ui.voice.title")}</span>
            <span className="plt-mono rounded-[2px] border border-[#aaaaaa]/30 bg-[#141619] px-1.5 py-0.5 text-[10px] text-[#aaaaaa]">
              {PROVIDER_LABELS[activeProviderId] ?? activeProviderId}
            </span>
          </div>

          <div className="space-y-3">
            {/* 总开关 */}
            <label className="flex cursor-pointer items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-2.5 py-2">
              <span className="text-white">{t("ui.voice.enable_label")}</span>
              <input
                type="checkbox"
                checked={enabled}
                onChange={(e) => setEnabled(e.target.checked)}
                className="h-4 w-4 accent-[#2b5945]"
              />
            </label>

            {/* 播报范围 */}
            <div className="space-y-1">
              <div className="text-[11px] text-[#aaaaaa]">{t("ui.voice.scope_label")}</div>
              <div className="grid grid-cols-2 gap-1 rounded-[4px] border border-[#aaaaaa]/25 bg-[#141619] p-0.5">
                <button
                  type="button"
                  onClick={() => setScope("all")}
                  className={clsx(
                    "rounded-[3px] py-1 text-[11px] font-medium transition-colors",
                    scope === "all" ? "bg-white text-[#1e2124]" : "text-[#aaaaaa] hover:text-white",
                  )}
                >
                  {t("ui.voice.scope_all")}
                </button>
                <button
                  type="button"
                  onClick={() => setScope("focus")}
                  className={clsx(
                    "rounded-[3px] py-1 text-[11px] font-medium transition-colors",
                    scope === "focus"
                      ? "bg-white text-[#1e2124]"
                      : "text-[#aaaaaa] hover:text-white",
                  )}
                >
                  {t("ui.voice.scope_focus")}
                </button>
              </div>
            </div>

            {/* 音量滑块 */}
            <div className="space-y-1">
              <div className="flex items-center justify-between text-[11px]">
                <span className="text-[#aaaaaa]">{t("ui.voice.volume_label")}</span>
                <span className="plt-mono text-white">{Math.round(volume * 100)}%</span>
              </div>
              <input
                type="range"
                aria-label={t("ui.voice.volume_label")}
                min={0}
                max={1}
                step={0.05}
                value={volume}
                onChange={(e) => setVolume(Number(e.target.value))}
                className="w-full accent-[#2b5945]"
              />
            </div>

            {/* 语速滑块 */}
            <div className="space-y-1">
              <div className="flex items-center justify-between text-[11px]">
                <span className="text-[#aaaaaa]">{t("ui.voice.rate_label")}</span>
                <span className="plt-mono text-white">{rate.toFixed(2)}x</span>
              </div>
              <input
                type="range"
                aria-label={t("ui.voice.rate_label")}
                min={0.7}
                max={1.5}
                step={0.05}
                value={rate}
                onChange={(e) => setRate(Number(e.target.value))}
                className="w-full accent-[#2b5945]"
              />
            </div>

            {/* 当前正在播报的字幕条 */}
            {speakingText && (
              <div className="plt-mono truncate rounded-[2px] border border-[#2b5945] bg-[#2b5945]/20 px-2 py-1 text-[10px] text-[#9ad9bc]">
                {speakingText}
              </div>
            )}

            {/* 底部测试 / 停止按钮 */}
            <div className="flex items-center gap-2 pt-1">
              <button
                type="button"
                onClick={testSpeak}
                className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-[4px] bg-white px-3 py-1.5 text-xs font-semibold text-[#1e2124] transition-colors hover:bg-[#e6e6e6]"
              >
                <Play className="h-3 w-3" />
                {t("ui.voice.test_btn")}
              </button>
              <button
                type="button"
                onClick={stopAll}
                className="inline-flex items-center justify-center gap-1 rounded-[4px] border border-[#aaaaaa]/35 px-2.5 py-1.5 text-xs text-[#aaaaaa] transition-colors hover:border-white hover:text-white"
              >
                <Square className="h-3 w-3" />
                {t("ui.voice.stop_btn")}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
