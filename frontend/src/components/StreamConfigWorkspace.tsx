import clsx from "clsx";
import { Cctv, Download, Loader2, Save, Trash2, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { t as translate, useI18n } from "../i18n";
import {
  createStreamConfig,
  deleteStreamConfig,
  exportStreamConfigs,
  fetchStreamConfig,
  fetchStreamsMeta,
  importStreamConfigs,
  probeRtspStream,
  updateStreamConfig,
} from "../sdk/api";
import { useStreamStore } from "../stores/useStreamStore";
import type { RtspProbeResult, StreamItemConfig, StreamsMeta } from "../types";
import { ConfirmDialog } from "./ConfirmDialog";
import { BasicTab } from "./stream-config/BasicTab";
import { CameraSidebar } from "./stream-config/CameraSidebar";
import { LiveInspector } from "./stream-config/LiveInspector";
import { PipelineTab } from "./stream-config/PipelineTab";
import { RulesTab } from "./stream-config/RulesTab";

export interface StreamConfigWorkspaceProps {
  /** 可选外部已加载的元信息；若未传入则组件自行加载 */
  meta?: StreamsMeta | null;
  /** 从其他视图跳转进来时预选的摄像头 ID */
  initialStreamId?: string | null;
  /** 点击右侧 Inspector 中的服务快捷入口时回调 */
  onJumpToService?: (serviceId: string) => void;
  /** 当存在未保存草稿时通知父级（用于切换主视图前的确认提示） */
  onDirtyChange?: (hasUnsaved: boolean) => void;
}

type ConfigTab = "ingest" | "reconnect" | "publish" | "inference";

const CONFIG_TAB_STORAGE_KEY = "cv_stream_config_active_tab";
const VALID_CONFIG_TABS: readonly ConfigTab[] = ["ingest", "reconnect", "publish", "inference"];

function loadSavedConfigTab(): ConfigTab {
  try {
    const raw = window.localStorage.getItem(CONFIG_TAB_STORAGE_KEY);
    if (raw && (VALID_CONFIG_TABS as readonly string[]).includes(raw)) {
      return raw as ConfigTab;
    }
  } catch {
    // 忽略 localStorage 不可用场景
  }
  return "ingest";
}

function saveConfigTab(tab: ConfigTab): void {
  try {
    window.localStorage.setItem(CONFIG_TAB_STORAGE_KEY, tab);
  } catch {
    // 忽略持久化异常
  }
}

function createDefaultDraft(
  index: number,
  defaultServiceId = "svc_mock_json",
  existingIds?: Set<string>,
): StreamItemConfig {
  let num = Math.max(1, index);
  let candidateId = `cam_${String(num).padStart(2, "0")}`;
  if (existingIds) {
    while (existingIds.has(candidateId)) {
      num += 1;
      candidateId = `cam_${String(num).padStart(2, "0")}`;
    }
  }
  return {
    stream_id: candidateId,
    name: translate("ui.modal.default_cam_name", { index: num }),
    rtsp_url: "rtsp://127.0.0.1:8554/mock/synthetic_1",
    enabled: true,
    target_fps: 12,
    width: 1280,
    height: 720,
    aspect_mode: "letterbox",
    transport: "tcp",
    read_timeout_sec: 5,
    reconnect: {
      max_retries: -1,
      base_delay_sec: 1,
      max_delay_sec: 30,
      backoff_factor: 2,
    },
    publish_enabled: true,
    publish_fps: 12,
    publish_width: 1280,
    publish_height: 720,
    publish_bitrate: "2M",
    publish_encoder: "auto",
    inference_service_id: defaultServiceId,
    rules: [
      {
        rule: "consecutive_alert",
        enabled: true,
        params: {
          min_consecutive_frames: 3,
          window_size: 5,
          min_hits_in_window: 3,
          cooldown_sec: 10,
        },
      },
    ],
  };
}

/**
 * 摄像头接入与单流规则链全页工作区（Palantir Gotham 暗色战术风）：
 * 支持摄像头增删改查、多路草稿暂存、RTSP 连通性探测、4 分组参数表单、推理服务绑定、单流规则链编辑及批量导入导出。
 */
export function StreamConfigWorkspace({
  meta: externalMeta,
  initialStreamId,
  onJumpToService,
  onDirtyChange,
}: StreamConfigWorkspaceProps) {
  const { locale, t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);
  const storeLoading = useStreamStore((s) => s.loading);
  const storeInitialized = useStreamStore((s) => s.initialized);
  const refreshStreams = useStreamStore((s) => s.refreshStreams);

  const [internalMeta, setInternalMeta] = useState<StreamsMeta | null>(null);
  const meta = externalMeta ?? internalMeta;
  const [selectedId, setSelectedId] = useState<string>("");
  const [activeTab, setActiveTabState] = useState<ConfigTab>(loadSavedConfigTab);
  const setActiveTab = useCallback((tab: ConfigTab) => {
    setActiveTabState(tab);
    saveConfigTab(tab);
  }, []);
  // 多路草稿暂存池：按 key（已有流为 stream_id，未保存新流为 __new_N）缓存草稿，切换左侧摄像头不丢失未保存改动
  const [newDraftIds, setNewDraftIds] = useState<string[]>([]);
  const [draftsById, setDraftsById] = useState<Record<string, StreamItemConfig>>({});
  const [savedConfigsById, setSavedConfigsById] = useState<Record<string, StreamItemConfig>>({});
  const [dirtyIds, setDirtyIds] = useState<Record<string, boolean>>({});
  const [loadErrorById, setLoadErrorById] = useState<Record<string, string>>({});
  const [hasRuleJsonError, setHasRuleJsonError] = useState(false);
  const draftsRef = useRef<Record<string, StreamItemConfig>>({});
  draftsRef.current = draftsById;
  const newSeqRef = useRef(0);
  const reqSeqRef = useRef(0);
  const initBaseRef = useRef<string | null>(null);
  const prevApiBaseRef = useRef<string>(apiBaseUrl);

  const [loadingConfig, setLoadingConfig] = useState(false);
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<RtspProbeResult | null>(null);
  const [feedback, setFeedback] = useState<{ type: "ok" | "err"; text: string } | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [pendingImportItems, setPendingImportItems] = useState<StreamItemConfig[] | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const appendNewCameraCard = useCallback(
    (baseCount: number) => {
      newSeqRef.current += 1;
      const key = `__new_${newSeqRef.current}`;
      const existingIds = new Set<string>([
        ...streams.map((s) => s.stream_id),
        ...Object.values(draftsRef.current).map((d) => d.stream_id),
      ]);
      const defaultServiceId = meta?.inference_services[0]?.service_id ?? "svc_mock_json";
      const nextDraft = createDefaultDraft(baseCount + 1, defaultServiceId, existingIds);
      setNewDraftIds((prev) => [...prev, key]);
      setDraftsById((prev) => ({ ...prev, [key]: nextDraft }));
      setSelectedId(key);
      setActiveTabState("ingest");
    },
    [streams, meta],
  );

  // 1) 未从外部传入 meta 时自行拉取后端元信息（依赖 locale 以支持中英热切换）
  useEffect(() => {
    void locale;
    if (externalMeta) return;
    let cancelled = false;
    void (async () => {
      try {
        const m = await fetchStreamsMeta(apiBaseUrl);
        if (!cancelled) {
          setInternalMeta(m);
        }
      } catch {
        // 忽略元信息加载错误，表单仍可降级运行
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [externalMeta, apiBaseUrl, locale]);

  // 1.1) 切换后端地址时清空本地暂存草稿，等待新后端首轮 streams 初始化完成
  useEffect(() => {
    if (prevApiBaseRef.current !== apiBaseUrl) {
      prevApiBaseRef.current = apiBaseUrl;
      initBaseRef.current = null;
      reqSeqRef.current += 1;
      setSelectedId("");
      setFeedback(null);
      setProbeResult(null);
      setNewDraftIds([]);
      setDraftsById({});
      setSavedConfigsById({});
      setDirtyIds({});
      draftsRef.current = {};
    }
  }, [apiBaseUrl]);

  // 1.2) 等待 store 初始化完成后再决定初始选中项，避免冷启动时误生成幽灵 __new_1 草稿
  const isStoreReady = storeInitialized ?? (streams.length > 0 || !storeLoading);
  useEffect(() => {
    if (!isStoreReady) return;
    if (initBaseRef.current === apiBaseUrl) return;
    initBaseRef.current = apiBaseUrl;

    if (initialStreamId && streams.some((s) => s.stream_id === initialStreamId)) {
      setSelectedId(initialStreamId);
    } else if (streams.length > 0) {
      setSelectedId(streams[0].stream_id);
    } else {
      appendNewCameraCard(0);
    }
  }, [apiBaseUrl, isStoreReady, streams, initialStreamId, appendNewCameraCard]);

  // 1.3) 若未合并 initialized 字段前首轮空列表触发了默认草稿，当真实 streams 到达且草稿未改动时自动收敛到首路摄像头
  useEffect(() => {
    if (storeInitialized !== undefined) return;
    if (streams.length === 0) return;
    if (
      selectedId.startsWith("__new_") &&
      newDraftIds.length === 1 &&
      Object.keys(dirtyIds).length === 0
    ) {
      setNewDraftIds([]);
      setDraftsById({});
      draftsRef.current = {};
      setSelectedId(
        initialStreamId && streams.some((s) => s.stream_id === initialStreamId)
          ? initialStreamId
          : streams[0].stream_id,
      );
    }
  }, [storeInitialized, streams, selectedId, newDraftIds.length, dirtyIds, initialStreamId]);

  // 2) 切换左侧流时保留当前记忆 Tab 并拉取完整配置（使用递增 reqSeqRef 防止快速切换时的竞态覆盖）
  useEffect(() => {
    if (!selectedId) return;
    setProbeResult(null);

    if (selectedId.startsWith("__new_") || draftsRef.current[selectedId]) {
      reqSeqRef.current += 1;
      setLoadingConfig(false);
      return;
    }

    const seq = ++reqSeqRef.current;
    setLoadingConfig(true);
    setLoadErrorById((prev) => {
      if (!(selectedId in prev)) return prev;
      const next = { ...prev };
      delete next[selectedId];
      return next;
    });
    void (async () => {
      try {
        const cfg = await fetchStreamConfig(apiBaseUrl, selectedId);
        if (reqSeqRef.current !== seq) return;
        setSavedConfigsById((prev) => ({ ...prev, [selectedId]: cfg }));
        setDraftsById((prev) => (prev[selectedId] ? prev : { ...prev, [selectedId]: cfg }));
      } catch (err) {
        if (reqSeqRef.current !== seq) return;
        const msg = err instanceof Error ? err.message : String(err);
        setLoadErrorById((prev) => ({ ...prev, [selectedId]: msg }));
        setFeedback({
          type: "err",
          text: msg,
        });
      } finally {
        if (reqSeqRef.current === seq) {
          setLoadingConfig(false);
        }
      }
    })();
  }, [selectedId, apiBaseUrl]);

  const isCreating = selectedId.startsWith("__new_");
  const loadedDraft = draftsById[selectedId];
  const loadError = !isCreating && !loadedDraft ? loadErrorById[selectedId] : undefined;
  const draft: StreamItemConfig =
    loadedDraft ?? createDefaultDraft(streams.length + newDraftIds.length + 1);
  const setDraft = (next: StreamItemConfig) => {
    setDraftsById((prev) => ({ ...prev, [selectedId]: next }));
    if (!selectedId.startsWith("__new_")) {
      setDirtyIds((prev) => (prev[selectedId] ? prev : { ...prev, [selectedId]: true }));
    }
  };
  const dirtyStreamIds = Object.keys(dirtyIds).filter((id) => dirtyIds[id] && draftsById[id]);
  const pendingNewIds = newDraftIds.filter((id) => Boolean(draftsById[id]));
  const pendingSaveCount = dirtyStreamIds.length + pendingNewIds.length;

  useEffect(() => {
    onDirtyChange?.(pendingSaveCount > 0);
  }, [pendingSaveCount, onDirtyChange]);

  const currentService = meta?.inference_services.find(
    (s) => s.service_id === draft.inference_service_id,
  );
  const currentLiveSummary = !isCreating
    ? (streams.find((s) => s.stream_id === selectedId) ?? null)
    : null;
  const enabledRulesCount = draft.rules.filter((r) => r.enabled).length;
  const currentDriverMeta = currentService
    ? meta?.inference_drivers.find((d) => d.name === currentService.driver)
    : undefined;
  const currentOutputMode = currentService?.output_mode ?? currentDriverMeta?.output_mode;
  const compatibleSingleRules = (meta?.single_rules ?? []).filter(
    (rm) => !currentOutputMode || rm.supported_modes.includes(currentOutputMode),
  );

  // 3) 保存前先对 RTSP 地址做轻量连通性探测，提前验证网络/鉴权并回显源流分辨率、帧率与编码
  const handleProbe = async () => {
    setProbing(true);
    setProbeResult(null);
    try {
      const res = await probeRtspStream(apiBaseUrl, {
        rtsp_url: draft.rtsp_url,
        transport: draft.transport,
        timeout_sec: 3.5,
        ...(!isCreating && draft.stream_id ? { stream_id: draft.stream_id } : {}),
      });
      setProbeResult(res);
    } catch (err) {
      setProbeResult({
        ok: false,
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setProbing(false);
    }
  };

  const validateDraftForSave = (item: StreamItemConfig): string | null => {
    const sid = item.stream_id.trim();
    if (!sid) return t("ui.modal.stream_id_label");
    if (!/^[a-zA-Z0-9_-]+$/.test(sid)) return `${t("ui.modal.stream_id_label")} (${sid})`;
    if (!item.rtsp_url.trim()) return t("ui.modal.rtsp_url_label");
    if (item.publish_enabled && !/^\d+(\.\d+)?[kKmM]?$/.test(item.publish_bitrate.trim())) {
      return `${t("ui.modal.publish_bitrate_label")} (${item.publish_bitrate || "empty"})`;
    }
    return null;
  };

  // 4) 批量保存：先全量校验所有待保存草稿，再逐路保存并清理对应 dirty/new 状态
  const handleSave = async () => {
    setFeedback(null);

    const toValidate: StreamItemConfig[] = [];
    for (const sid of dirtyStreamIds) {
      const d = draftsRef.current[sid];
      if (d) toValidate.push(d);
    }
    for (const tempKey of pendingNewIds) {
      const d = draftsRef.current[tempKey];
      if (d) toValidate.push(d);
    }
    if (toValidate.length === 0 && !isCreating && selectedId) {
      toValidate.push(draft);
    }

    for (const item of toValidate) {
      const reason = validateDraftForSave(item);
      if (reason) {
        setFeedback({
          type: "err",
          text: t("ui.modal.batch_validation_error", {
            name: item.name || item.stream_id || "?",
            reason,
          }),
        });
        return;
      }
    }

    setSaving(true);
    try {
      let savedCount = 0;
      let createdCount = 0;
      let lastCreatedName = "";

      for (const sid of dirtyStreamIds) {
        const itemDraft = draftsRef.current[sid];
        if (!itemDraft) continue;
        await updateStreamConfig(apiBaseUrl, sid, itemDraft);
        savedCount += 1;
        setSavedConfigsById((prev) => ({ ...prev, [sid]: itemDraft }));
        setDirtyIds((prev) => {
          const next = { ...prev };
          delete next[sid];
          return next;
        });
      }

      for (const tempKey of pendingNewIds) {
        const itemDraft = draftsRef.current[tempKey];
        if (!itemDraft) continue;
        await createStreamConfig(apiBaseUrl, itemDraft);
        savedCount += 1;
        createdCount += 1;
        lastCreatedName = itemDraft.name;
        setNewDraftIds((prev) => prev.filter((k) => k !== tempKey));
        setSavedConfigsById((prev) => ({ ...prev, [itemDraft.stream_id]: itemDraft }));
        setDraftsById((prev) => {
          const next = { ...prev };
          delete next[tempKey];
          next[itemDraft.stream_id] = itemDraft;
          return next;
        });
        setSelectedId((cur) => (cur === tempKey ? itemDraft.stream_id : cur));
      }

      if (savedCount === 0 && !isCreating && selectedId) {
        await updateStreamConfig(apiBaseUrl, draft.stream_id, draft);
        setSavedConfigsById((prev) => ({ ...prev, [draft.stream_id]: draft }));
        savedCount = 1;
      }

      if (savedCount > 1) {
        setFeedback({
          type: "ok",
          text: t("ui.modal.feedback_batch_saved", { count: savedCount }),
        });
      } else if (createdCount === 1) {
        setFeedback({
          type: "ok",
          text: t("ui.modal.feedback_created", { name: lastCreatedName }),
        });
      } else {
        setFeedback({ type: "ok", text: t("ui.modal.feedback_updated", { name: draft.name }) });
      }
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      await refreshStreams();
      setSaving(false);
    }
  };

  // 5) 删除摄像头：待新增卡片直接从本地列表移除；已有摄像头需二次确认后停止后端管线并删库
  const handleDelete = async () => {
    if (isCreating) {
      const remainingNew = newDraftIds.filter((k) => k !== selectedId);
      setNewDraftIds(remainingNew);
      setDraftsById((prev) => {
        const next = { ...prev };
        delete next[selectedId];
        return next;
      });
      if (remainingNew.length > 0) {
        setSelectedId(remainingNew[remainingNew.length - 1]);
      } else if (streams.length > 0) {
        setSelectedId(streams[0].stream_id);
      } else {
        appendNewCameraCard(0);
      }
      return;
    }

    const targetId = draft.stream_id;
    setConfirmDeleteId(targetId);
  };

  const executeDeleteCamera = async (targetId: string) => {
    setConfirmDeleteId(null);

    setSaving(true);
    setFeedback(null);
    try {
      await deleteStreamConfig(apiBaseUrl, targetId);
      setDraftsById((prev) => {
        const next = { ...prev };
        delete next[targetId];
        return next;
      });
      setSavedConfigsById((prev) => {
        const next = { ...prev };
        delete next[targetId];
        return next;
      });
      setDirtyIds((prev) => {
        const next = { ...prev };
        delete next[targetId];
        return next;
      });
      await refreshStreams();
      // 读取最新 store 状态避免闭包陈旧值
      const remaining = useStreamStore.getState().streams.filter((s) => s.stream_id !== targetId);
      if (remaining.length > 0) {
        setSelectedId(remaining[0].stream_id);
      } else if (newDraftIds.length > 0) {
        setSelectedId(newDraftIds[0]);
      } else {
        appendNewCameraCard(0);
      }
      setFeedback({ type: "ok", text: t("ui.modal.feedback_deleted", { stream_id: targetId }) });
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setSaving(false);
    }
  };

  // 6) 批量导出
  const handleExport = async () => {
    try {
      const items = await exportStreamConfigs(apiBaseUrl);
      const blob = new Blob([JSON.stringify({ items }, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `cv-streams-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    }
  };

  // 7) 批量导入
  const executeImportItems = async (items: StreamItemConfig[]) => {
    try {
      const res = await importStreamConfigs(apiBaseUrl, items, false);
      setNewDraftIds([]);
      setDraftsById({});
      setSavedConfigsById({});
      setDirtyIds({});
      await refreshStreams();
      const latestStreams = useStreamStore.getState().streams;
      if (latestStreams.length > 0) {
        const stillExists = latestStreams.some((s) => s.stream_id === selectedId);
        if (!stillExists) {
          setSelectedId(latestStreams[0].stream_id);
        }
      } else {
        appendNewCameraCard(0);
      }
      setFeedback({ type: "ok", text: t("ui.modal.feedback_imported", { count: res.imported }) });
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    }
  };

  const handleImportFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as { items?: StreamItemConfig[] } | StreamItemConfig[];
      const items = Array.isArray(parsed) ? parsed : (parsed.items ?? []);
      if (pendingSaveCount > 0) {
        setPendingImportItems(items);
        return;
      }
      await executeImportItems(items);
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      e.target.value = "";
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-[var(--plt-surface)]">
      {/* 工作区顶栏：标明 /02 摄像头接入 与批量导入导出工具 */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--plt-hairline)] px-6 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            <span className="plt-mono text-[11px] text-[var(--plt-graphite)]">/02</span>
            <Cctv className="h-4 w-4 text-[var(--plt-silver)]" />
            <h2 className="text-sm font-semibold text-[var(--plt-ink-on-dark)]">
              {t("ui.nav.cameras")}
            </h2>
            <span className="plt-mono text-[10px] tracking-[0.06em] text-[var(--plt-graphite)] uppercase">
              {t("ui.nav.cameras_tag")}
            </span>
          </div>
          <p className="mt-0.5 text-[11px] text-[var(--plt-graphite)]">
            {t("ui.nav.cameras_desc")}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void handleExport()}
            className="inline-flex items-center gap-1 rounded-[4px] border border-[var(--plt-hairline-strong)] bg-transparent px-2.5 py-1 text-xs text-[var(--plt-silver)] hover:border-white hover:text-white"
          >
            <Download className="h-3.5 w-3.5" />
            {t("ui.modal.export_json")}
          </button>
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-1 rounded-[4px] border border-[var(--plt-hairline-strong)] bg-transparent px-2.5 py-1 text-xs text-[var(--plt-silver)] hover:border-white hover:text-white"
          >
            <Upload className="h-3.5 w-3.5" />
            {t("ui.modal.import_json")}
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept="application/json"
            onChange={(e) => void handleImportFile(e)}
            className="hidden"
          />
        </div>
      </div>

      <div className="flex min-h-0 flex-1 overflow-hidden xl:grid xl:grid-cols-[minmax(240px,20%)_minmax(480px,46%)_minmax(340px,34%)]">
        <CameraSidebar
          streams={streams}
          newDraftIds={newDraftIds}
          draftsById={draftsById}
          dirtyIds={dirtyIds}
          selectedId={selectedId}
          onSelect={setSelectedId}
          onAddNew={() => appendNewCameraCard(streams.length + newDraftIds.length)}
        />

        {/* 中央 4-Tab 表单区（占 46%） */}
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-[var(--plt-surface)]">
          <div className="border-b border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-6 py-2">
            <div role="tablist" className="flex w-full items-center gap-1">
              {(
                [
                  { id: "ingest", label: t("ui.modal.tab_ingest") },
                  { id: "reconnect", label: t("ui.modal.tab_reconnect") },
                  { id: "publish", label: t("ui.modal.tab_publish") },
                  { id: "inference", label: t("ui.modal.tab_inference") },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={activeTab === tab.id}
                  onClick={() => setActiveTab(tab.id)}
                  className={clsx(
                    "plt-mono rounded-[3px] px-3 py-1.5 text-xs font-medium transition-colors",
                    activeTab === tab.id
                      ? "bg-white text-[var(--plt-surface)]"
                      : "text-[var(--plt-silver)] hover:bg-white/10 hover:text-white",
                  )}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </div>

          <div className="flex-1 overflow-y-auto px-6 py-5 text-xs">
            {loadingConfig ? (
              <div className="flex h-full items-center justify-center text-[var(--plt-silver)]">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                {t("ui.modal.loading_config")}
              </div>
            ) : loadError ? (
              <div className="rounded-[2px] border border-[var(--plt-error)]/45 bg-[var(--plt-error)]/10 px-4 py-3 text-xs text-[var(--plt-error)]">
                {loadError}
              </div>
            ) : (
              <div className="space-y-4">
                {activeTab === "ingest" && (
                  <BasicTab
                    draft={draft}
                    isCreating={isCreating}
                    probing={probing}
                    probeResult={probeResult}
                    onChange={setDraft}
                    onProbe={() => void handleProbe()}
                  />
                )}
                {(activeTab === "reconnect" || activeTab === "publish") && (
                  <PipelineTab mode={activeTab} draft={draft} meta={meta} onChange={setDraft} />
                )}
                {activeTab === "inference" && (
                  <RulesTab
                    draft={draft}
                    meta={meta}
                    currentDriverMeta={currentDriverMeta}
                    currentOutputMode={currentOutputMode}
                    compatibleSingleRules={compatibleSingleRules}
                    onChange={setDraft}
                    onValidationChange={setHasRuleJsonError}
                  />
                )}
              </div>
            )}
          </div>

          <div className="border-t border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-6 py-3">
            <div className="flex w-full items-center justify-between gap-3">
              <div className="min-w-0 flex-1 text-xs">
                {feedback && (
                  <span
                    className={clsx(
                      "truncate",
                      feedback.type === "ok"
                        ? "text-[var(--plt-accent-bright)]"
                        : "text-[var(--plt-error)]",
                    )}
                  >
                    {feedback.text}
                  </span>
                )}
              </div>

              <div className="flex shrink-0 items-center gap-2">
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleDelete()}
                  className="inline-flex items-center gap-1.5 rounded-[4px] border border-[var(--plt-error)]/50 bg-[var(--plt-error)]/10 px-3 py-1.5 text-xs font-medium text-[var(--plt-error)] hover:bg-[var(--plt-error)]/20 disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  {t("ui.modal.delete")}
                </button>
                <button
                  type="button"
                  disabled={
                    saving ||
                    Boolean(loadError) ||
                    hasRuleJsonError ||
                    !draft.stream_id ||
                    !draft.rtsp_url
                  }
                  onClick={() => void handleSave()}
                  className="inline-flex items-center gap-1.5 rounded-[4px] bg-white px-4 py-1.5 text-xs font-semibold text-[var(--plt-surface)] hover:bg-[#e6e6e6] disabled:opacity-50"
                >
                  {saving ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Save className="h-3.5 w-3.5" />
                  )}
                  {pendingSaveCount > 1
                    ? t("ui.modal.save_all_dirty", { count: pendingSaveCount })
                    : isCreating
                      ? t("ui.modal.save_create")
                      : t("ui.modal.save_update")}
                </button>
              </div>
            </div>
          </div>
        </div>

        <LiveInspector
          selectedId={selectedId}
          isCreating={isCreating}
          isDirty={Boolean(dirtyIds[selectedId])}
          draft={draft}
          savedConfig={isCreating ? null : (savedConfigsById[selectedId] ?? null)}
          meta={meta}
          currentLiveSummary={currentLiveSummary}
          currentService={currentService}
          enabledRulesCount={enabledRulesCount}
          onJumpToService={onJumpToService}
        />
      </div>

      <ConfirmDialog
        open={confirmDeleteId !== null}
        title={t("ui.modal.delete")}
        message={t("ui.modal.confirm_delete_camera", {
          name: draft.name || confirmDeleteId || "",
        })}
        variant="danger"
        onCancel={() => setConfirmDeleteId(null)}
        onConfirm={() => {
          if (confirmDeleteId) void executeDeleteCamera(confirmDeleteId);
        }}
      />

      <ConfirmDialog
        open={pendingImportItems !== null}
        title={t("ui.modal.import_json")}
        message={t("ui.modal.confirm_import_overwrite", { count: pendingSaveCount })}
        variant="danger"
        onCancel={() => setPendingImportItems(null)}
        onConfirm={() => {
          if (!pendingImportItems) return;
          const items = pendingImportItems;
          setPendingImportItems(null);
          void executeImportItems(items);
        }}
      />
    </div>
  );
}
