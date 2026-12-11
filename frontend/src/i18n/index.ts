import { useCallback } from "react";
import { create } from "zustand";
import type { BizLogEntry } from "../types";
import { enUS } from "./locales/en-US";
import { type MessageKey, zhCN } from "./locales/zh-CN";

export type Locale = "zh-CN" | "en-US";
export type { MessageKey };

const STORAGE_KEY = "cv_stream_locale";

const CATALOGS: Record<Locale, Record<MessageKey, string>> = {
  "zh-CN": zhCN,
  "en-US": enUS,
};

/** 首次加载时探测初始语言：优先读取 localStorage，未设置时根据浏览器语言自动匹配，默认回退 zh-CN。 */
export function detectInitialLocale(): Locale {
  if (typeof window !== "undefined") {
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (saved === "zh-CN" || saved === "en-US") {
        return saved;
      }
    } catch {
      // 忽略受限存储环境下的读取异常
    }
    const navLang = window.navigator.language?.toLowerCase() ?? "";
    if (navLang.startsWith("en")) {
      return "en-US";
    }
  }
  return "zh-CN";
}

function syncDocumentMetadata(locale: Locale): void {
  if (typeof document === "undefined") return;
  document.documentElement.lang = locale;
  document.title = CATALOGS[locale]["ui.app.window_title"];
}

interface LocaleStoreState {
  locale: Locale;
  setLocale: (next: Locale) => void;
}

const initialLocale = detectInitialLocale();
syncDocumentMetadata(initialLocale);

export const useLocaleStore = create<LocaleStoreState>((set) => ({
  locale: initialLocale,
  setLocale: (next) => {
    // 1) 持久化用户语言选择并同步更新 <html lang> 与页面/Electron 窗口标题
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem(STORAGE_KEY, next);
      } catch {
        // 忽略受限存储环境下的写入异常
      }
    }
    syncDocumentMetadata(next);
    set({ locale: next });
  },
}));

/** 非 React 模块（如 sdk/api.ts）读取当前语言的快捷入口。 */
export function getCurrentLocale(): Locale {
  return useLocaleStore.getState().locale;
}

function interpolate(template: string, params?: Record<string, unknown>): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, key: string) => {
    const val = Object.hasOwn(params, key) ? params[key] : undefined;
    return val === undefined || val === null ? match : String(val);
  });
}

/** 前端核心翻译函数：TS 编译期校验 key 合法性，支持 {param} 命名占位符插值。 */
export function t(key: MessageKey, params?: Record<string, unknown>, locale?: Locale): string {
  const active = locale ?? getCurrentLocale();
  const template = CATALOGS[active][key] ?? CATALOGS["zh-CN"][key] ?? key;
  return interpolate(template, params);
}

/** 动态键翻译函数（供后端下发的 voice.text_key 等运行时键查表，未命中安全回退 fallback）。 */
export function tDynamic(
  key: string,
  params?: Record<string, unknown>,
  fallback = "",
  locale?: Locale,
): string {
  const active = locale ?? getCurrentLocale();
  const catalog = CATALOGS[active] as Record<string, string>;
  if (Object.hasOwn(catalog, key)) {
    return interpolate(catalog[key], params);
  }
  return fallback || key;
}

/**
 * 实时/历史业务日志动态翻译桥接函数：
 * 1) 若后端下发了结构化 message_key 且命中前端词条表，则按当前前端语言即时渲染（实现一键切换秒翻历史日志）。
 * 2) 若携带标准 error_code（如 E-RTSP-001），同步按当前前端语言翻译排查建议 hint。
 * 3) 对未携带 message_key 的自定义裸文本日志，安全降级返回后端原始 message / hint。
 */
export function formatBizLog(
  entry: BizLogEntry,
  locale?: Locale,
): { message: string; hint: string | null } {
  const active = locale ?? getCurrentLocale();
  const catalog = CATALOGS[active] as Record<string, string>;

  let message = entry.message;
  if (entry.message_key && Object.hasOwn(catalog, entry.message_key)) {
    message = interpolate(catalog[entry.message_key], entry.message_params);
  }

  let hint = entry.hint;
  if (entry.error_code) {
    const hintKey = `log.err.${entry.error_code.toLowerCase().replace(/-/g, "_")}_hint`;
    if (Object.hasOwn(catalog, hintKey)) {
      hint = catalog[hintKey];
    }
  }

  return { message, hint };
}

/** React 组件统一国际化 Hook：自动订阅 locale 变更，切换语言时触发整站响应式重渲染。 */
export function useI18n() {
  const locale = useLocaleStore((s) => s.locale);
  const setLocale = useLocaleStore((s) => s.setLocale);

  const translate = useCallback(
    (key: MessageKey, params?: Record<string, unknown>) => t(key, params, locale),
    [locale],
  );

  const localizeBizLog = useCallback((entry: BizLogEntry) => formatBizLog(entry, locale), [locale]);

  return {
    locale,
    setLocale,
    t: translate,
    formatBizLog: localizeBizLog,
  };
}
