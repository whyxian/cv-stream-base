import { Component, type ErrorInfo, type ReactNode, StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { getCurrentLocale, tDynamic } from "./i18n";
import "./index.css";

interface ErrorBoundaryState {
  error: Error | null;
}

/**
 * 顶层渲染错误边界：捕获未处理组件异常并展示 Palantir 暗色兜底界面与重载入口。
 */
class ErrorBoundary extends Component<{ children: ReactNode }, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("[ErrorBoundary]", error, info.componentStack);
  }

  render() {
    if (this.state.error) {
      const isEn = getCurrentLocale() === "en-US";
      const title = tDynamic(
        "ui.error.runtime_title",
        undefined,
        isEn ? "RUNTIME ERROR" : "运行时异常",
      );
      const fallbackDesc = tDynamic(
        "ui.error.runtime_desc",
        undefined,
        isEn ? "Unexpected rendering failure." : "页面渲染发生未预期异常。",
      );
      const reloadLabel = tDynamic("ui.error.reload", undefined, isEn ? "Reload" : "重新加载");
      return (
        <div className="min-h-screen w-full bg-[#141619] text-[#ffffff] flex items-center justify-center p-6">
          <div className="max-w-md w-full bg-[#1e2124] border border-[#ff4136]/60 rounded-[3px] p-5 space-y-4">
            <div className="flex items-center gap-2 text-[#ff4136] text-xs font-semibold tracking-wider uppercase">
              <span className="inline-block w-2 h-2 rounded-full bg-[#ff4136]" />
              <span>{title}</span>
            </div>
            <p className="text-sm text-[#aaaaaa] break-words">
              {this.state.error.message || fallbackDesc}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="px-3 py-1.5 text-xs font-medium bg-[#2b5945] hover:bg-[#3d8b68] text-[#ffffff] border border-[#3d8b68] rounded-[3px] transition-colors cursor-pointer"
            >
              {reloadLabel}
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

const rootEl = document.getElementById("root");
if (rootEl) {
  createRoot(rootEl).render(
    <StrictMode>
      <ErrorBoundary>
        <App />
      </ErrorBoundary>
    </StrictMode>,
  );
}
