import { useEffect, useRef, useState } from "react";
import {
  ArrowUpRight,
  Cctv,
  CheckCircle2,
  Download,
  Loader2,
  Plus,
  Radio,
  Save,
  SlidersHorizontal,
  Trash2,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import clsx from "clsx";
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
import { DynamicParamsForm } from "./DynamicParamsForm";

export interface StreamConfigWorkspaceProps {
  /** 可选外部已加载的元信息；若未传入则组件自行加载 */
  meta?: StreamsMeta | null;
  /** 从其他视图跳转进来时预选的摄像头 ID */
  initialStreamId?: string | null;
  /** 点击右侧 Inspector 中的服务快捷入口时回调 */
  onJumpToService?: (serviceId: string) => void;
}

type ConfigTab = "ingest" | "reconnect" | "publish" | "inference";

const RESOLUTION_PRESETS = [
  { label: "720p (1280×720)", w: 1280, h: 720 },
  { label: "1080p (1920×1080)", w: 1920, h: 1080 },
  { label: "VGA (640×480)", w: 640, h: 480 },
];

// 生成新增摄像头时的默认配置草稿（默认 TCP 防花屏、无限指数退避重连、auto 自动选最优编码器）
function createDefaultDraft(index: number): StreamItemConfig {
  return {
    stream_id: `cam_${String(index).padStart(2, "0")}`,
    name: translate("ui.modal.default_cam_name", { index }),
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
    inference_service_id: "svc_mock_json",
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
}: StreamConfigWorkspaceProps) {
  const { locale, t } = useI18n();
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);
  const refreshStreams = useStreamStore((s) => s.refreshStreams);

  const [internalMeta, setInternalMeta] = useState<StreamsMeta | null>(null);
  const meta = externalMeta ?? internalMeta;
  const [selectedId, setSelectedId] = useState<string>("");
  const [activeTab, setActiveTab] = useState<ConfigTab>("ingest");
  // 多路草稿暂存池：按 key（已有流为 stream_id，未保存新流为 __new_N）缓存草稿，切换左侧摄像头不丢失未保存改动
  const [newDraftIds, setNewDraftIds] = useState<string[]>([]);
  const [draftsById, setDraftsById] = useState<Record<string, StreamItemConfig>>({});
  const [dirtyIds, setDirtyIds] = useState<Record<string, boolean>>({});
  const draftsRef = useRef<Record<string, StreamItemConfig>>({});
  draftsRef.current = draftsById;
  const newSeqRef = useRef(0);

  const [loadingConfig, setLoadingConfig] = useState(false);
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<RtspProbeResult | null>(null);
  const [feedback, setFeedback] = useState<{ type: "ok" | "err"; text: string } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // 辅助：在左侧列表底部追加一张新的待保存摄像头卡片并立即选中，同时重置右侧到 /01 基础与拉流
  const appendNewCameraCard = (baseCount: number) => {
    newSeqRef.current += 1;
    const key = `__new_${newSeqRef.current}`;
    const nextDraft = createDefaultDraft(baseCount + 1);
    setNewDraftIds((prev) => [...prev, key]);
    setDraftsById((prev) => ({ ...prev, [key]: nextDraft }));
    setSelectedId(key);
    setActiveTab("ingest");
  };

  // 1) 未从外部传入 meta 时自行拉取后端元信息
  useEffect(() => {
    if (externalMeta) return;
    void (async () => {
      try {
        const m = await fetchStreamsMeta(apiBaseUrl);
        setInternalMeta(m);
      } catch {
        // 忽略元信息加载错误，表单仍可降级运行
      }
    })();
  }, [externalMeta, apiBaseUrl, locale]);

  // 1.1) 首次挂载或切换后端地址时：默认收起抽屉展示全宽总览表；若从外部跳转带入 initialStreamId 则直接打开该摄像头抽屉
  useEffect(() => {
    setFeedback(null);
    setProbeResult(null);
    setActiveTab("ingest");
    setNewDraftIds([]);
    setDraftsById({});
    setDirtyIds({});
    draftsRef.current = {};

    if (initialStreamId && streams.some((s) => s.stream_id === initialStreamId)) {
      setSelectedId(initialStreamId);
    } else {
      setSelectedId("");
    }
  }, [apiBaseUrl, initialStreamId]); // eslint-disable-line react-hooks/exhaustive-deps

  // Esc 收起抽屉
  useEffect(() => {
    if (!selectedId) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSelectedId("");
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [selectedId]);

  // 2) 切换左侧流时一律重置到 /01 基础与拉流，并优先命中本地暂存草稿，未缓存时再拉取后端完整配置
  useEffect(() => {
    if (!selectedId) return;
    setActiveTab("ingest");
    setProbeResult(null);

    if (selectedId.startsWith("__new_") || draftsRef.current[selectedId]) {
      return;
    }

    setLoadingConfig(true);
    void (async () => {
      try {
        const cfg = await fetchStreamConfig(apiBaseUrl, selectedId);
        setDraftsById((prev) => (prev[selectedId] ? prev : { ...prev, [selectedId]: cfg }));
      } catch (err) {
        setFeedback({
          type: "err",
          text: err instanceof Error ? err.message : String(err),
        });
      } finally {
        setLoadingConfig(false);
      }
    })();
  }, [selectedId, apiBaseUrl]); // eslint-disable-line react-hooks/exhaustive-deps

  const isCreating = selectedId.startsWith("__new_");
  const draft: StreamItemConfig =
    draftsById[selectedId] ?? createDefaultDraft(streams.length + newDraftIds.length + 1);
  const setDraft = (next: StreamItemConfig) => {
    setDraftsById((prev) => ({ ...prev, [selectedId]: next }));
    if (!selectedId.startsWith("__new_")) {
      setDirtyIds((prev) => (prev[selectedId] ? prev : { ...prev, [selectedId]: true }));
    }
  };
  const dirtyStreamIds = Object.keys(dirtyIds).filter((id) => dirtyIds[id] && draftsById[id]);
  const pendingNewIds = newDraftIds.filter((id) => Boolean(draftsById[id]));
  const pendingSaveCount = dirtyStreamIds.length + pendingNewIds.length;
  const currentService = meta?.inference_services.find(
    (s) => s.service_id === draft.inference_service_id,
  );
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

  // 4) 批量保存所有已修改的已有摄像头与所有待新增的摄像头卡片（未改动摄像头完全不重启）
  const handleSave = async () => {
    setSaving(true);
    setFeedback(null);
    try {
      let savedCount = 0;
      const clearedDirty: string[] = [];
      const createdMap: Array<{ tempKey: string; item: StreamItemConfig }> = [];

      // 4.1) 逐路更新已修改的已有摄像头
      for (const sid of dirtyStreamIds) {
        const itemDraft = draftsById[sid];
        if (!itemDraft) continue;
        await updateStreamConfig(apiBaseUrl, sid, itemDraft);
        clearedDirty.push(sid);
        savedCount += 1;
      }

      // 4.2) 逐路创建左侧列表中所有待新增的摄像头卡片
      for (const tempKey of pendingNewIds) {
        const itemDraft = draftsById[tempKey];
        if (!itemDraft) continue;
        await createStreamConfig(apiBaseUrl, itemDraft);
        createdMap.push({ tempKey, item: itemDraft });
        savedCount += 1;
      }

      // 4.3) 若未改任何字段且无新增卡片，仍允许保存当前选中摄像头触发热重载
      if (savedCount === 0 && !isCreating && selectedId) {
        await updateStreamConfig(apiBaseUrl, draft.stream_id, draft);
        savedCount = 1;
      }

      if (clearedDirty.length > 0) {
        setDirtyIds((prev) => {
          const next = { ...prev };
          for (const sid of clearedDirty) delete next[sid];
          return next;
        });
      }

      if (createdMap.length > 0) {
        const createdTempKeys = new Set(createdMap.map((c) => c.tempKey));
        setNewDraftIds((prev) => prev.filter((k) => !createdTempKeys.has(k)));
        setDraftsById((prev) => {
          const next = { ...prev };
          for (const { tempKey, item } of createdMap) {
            delete next[tempKey];
            next[item.stream_id] = item;
          }
          return next;
        });
        const matchedSelected = createdMap.find((c) => c.tempKey === selectedId);
        if (matchedSelected) {
          setSelectedId(matchedSelected.item.stream_id);
        }
      }

      if (savedCount > 1) {
        setFeedback({ type: "ok", text: t("ui.modal.feedback_batch_saved", { count: savedCount }) });
      } else if (createdMap.length === 1) {
        setFeedback({
          type: "ok",
          text: t("ui.modal.feedback_created", { name: createdMap[0].item.name }),
        });
      } else {
        setFeedback({ type: "ok", text: t("ui.modal.feedback_updated", { name: draft.name }) });
      }
      await refreshStreams();
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setSaving(false);
    }
  };

  // 5) 删除摄像头：待新增卡片直接从本地列表移除；已有摄像头则停止后端管线并删库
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

    setSaving(true);
    setFeedback(null);
    try {
      const targetId = draft.stream_id;
      await deleteStreamConfig(apiBaseUrl, targetId);
      setDraftsById((prev) => {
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
      const remaining = streams.filter((s) => s.stream_id !== targetId);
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

  // 6) 批量导出：拉取后端全量配置并生成带日期戳的 JSON Blob，通过临时 ObjectURL 触发下载后立即释放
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
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : String(err),
      });
    }
  };

  // 7) 批量导入：兼容 { items: [...] } 包装结构与纯数组 JSON，导入热生效后刷新列表；重置 input.value 以支持重复导入同名文件
  const handleImportFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as { items?: StreamItemConfig[] } | StreamItemConfig[];
      const items = Array.isArray(parsed) ? parsed : (parsed.items ?? []);
      const res = await importStreamConfigs(apiBaseUrl, items, false);
      setNewDraftIds([]);
      setDraftsById({});
      setDirtyIds({});
      await refreshStreams();
      setFeedback({ type: "ok", text: t("ui.modal.feedback_imported", { count: res.imported }) });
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
    <div className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-[#1e2124]">
      {/* 工作区顶栏：标明 /02 摄像头接入 与批量导入导出工具 */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#aaaaaa]/25 bg-[#1e2124] px-6 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            <span className="plt-mono text-[11px] text-[#767676]">/02</span>
            <Cctv className="h-4 w-4 text-[#aaaaaa]" />
            <h2 className="text-sm font-semibold text-white">{t("ui.nav.cameras")}</h2>
            <span className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
              {t("ui.nav.cameras_tag")}
            </span>
          </div>
          <p className="mt-0.5 text-[11px] text-[#767676]">{t("ui.nav.cameras_desc")}</p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void handleExport()}
            className="inline-flex items-center gap-1 rounded-[4px] border border-[#aaaaaa]/35 bg-transparent px-2.5 py-1.5 text-xs text-[#aaaaaa] hover:border-white hover:text-white"
          >
            <Download className="h-3.5 w-3.5" />
            {t("ui.modal.export_json")}
          </button>
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-1 rounded-[4px] border border-[#aaaaaa]/35 bg-transparent px-2.5 py-1.5 text-xs text-[#aaaaaa] hover:border-white hover:text-white"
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
          <button
            type="button"
            onClick={() => appendNewCameraCard(streams.length + newDraftIds.length)}
            className="inline-flex items-center gap-1.5 rounded-[4px] bg-white px-3 py-1.5 text-xs font-semibold text-[#1e2124] hover:bg-[#e6e6e6]"
          >
            <Plus className="h-3.5 w-3.5" />
            {t("ui.modal.add_camera")}
          </button>
        </div>
      </div>

      {/* 主区域：全宽战术总览表 + 右侧 640px 滑出编辑抽屉 */}
      <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden bg-[#141619]">
        {(pendingSaveCount > 0 || feedback) && (
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#aaaaaa]/20 bg-[#141619] px-6 py-2 text-xs">
            <div className="flex items-center gap-3">
              {pendingSaveCount > 0 && (
                <span className="plt-mono rounded-[2px] border border-[#d4a017]/60 bg-[#d4a017]/15 px-2 py-0.5 text-[11px] text-[#f5d061]">
                  {t("ui.table.unsaved_banner")} ({pendingSaveCount})
                </span>
              )}
              {feedback && (
                <span className={feedback.type === "ok" ? "text-[#3d8b68]" : "text-[#ff4136]"}>
                  {feedback.text}
                </span>
              )}
            </div>
            {pendingSaveCount > 0 && (
              <button
                type="button"
                disabled={saving}
                onClick={() => void handleSave()}
                className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#3d8b68] bg-[#2b5945] px-3 py-1 text-xs font-semibold text-white hover:bg-[#356d55] disabled:opacity-50"
              >
                {saving ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Save className="h-3.5 w-3.5" />
                )}
                {pendingSaveCount > 1
                  ? t("ui.modal.save_all_dirty", { count: pendingSaveCount })
                  : t("ui.modal.save_update")}
              </button>
            )}
          </div>
        )}

        {/* 全宽摄像头战术总览表 */}
        <div className="flex-1 overflow-auto">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 z-10 border-b border-[#aaaaaa]/25 bg-[#1e2124]">
              <tr className="plt-mono text-[10px] tracking-[0.06em] text-[#767676] uppercase">
                <th className="px-6 py-2.5 font-medium">{t("ui.table.col_id")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_name")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_status")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_metrics")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_service")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_rules")}</th>
                <th className="px-4 py-2.5 font-medium">{t("ui.table.col_rtsp")}</th>
                <th className="px-6 py-2.5 text-right font-medium">{t("ui.table.col_action")}</th>
              </tr>
            </thead>
            <tbody>
              {streams.map((item) => {
                const active = selectedId === item.stream_id;
                const isDirty = Boolean(dirtyIds[item.stream_id]);
                const displayName = draftsById[item.stream_id]?.name ?? item.name;
                const displayService =
                  draftsById[item.stream_id]?.inference_service_id ?? item.inference_service_id;
                const displayRtsp = draftsById[item.stream_id]?.rtsp_url ?? item.rtsp_url ?? "--";
                const displayRulesCount = draftsById[item.stream_id]
                  ? draftsById[item.stream_id].rules.filter((r) => r.enabled).length
                  : (item.rules_count ?? 0);
                return (
                  <tr
                    key={item.stream_id}
                    onClick={() => setSelectedId(item.stream_id)}
                    className={clsx(
                      "cursor-pointer border-b border-[#aaaaaa]/15 transition-colors",
                      active ? "bg-[#1e2124]" : "hover:bg-[#1e2124]/70",
                    )}
                  >
                    <td className="plt-mono px-6 py-3 font-medium text-white">
                      <span
                        className={clsx(
                          "inline-flex items-center gap-2 border-l-2 pl-2.5",
                          active ? "border-[#3d8b68]" : "border-transparent",
                        )}
                      >
                        {item.stream_id}
                        {isDirty && (
                          <span className="rounded-[2px] border border-[#d4a017]/50 bg-[#d4a017]/15 px-1 text-[9px] font-semibold text-[#d4a017]">
                            {t("ui.modal.unsaved_badge")}
                          </span>
                        )}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-medium text-white">{displayName}</td>
                    <td className="px-4 py-3">
                      {item.state === "RUNNING" ? (
                        <span className="plt-mono inline-flex items-center gap-1.5 text-[11px] text-[#9ad9bc]">
                          <span className="h-2 w-2 rounded-full bg-[#3d8b68]" />
                          RUNNING
                        </span>
                      ) : item.enabled === false || item.state === "STOPPED" ? (
                        <span className="plt-mono inline-flex items-center gap-1.5 text-[11px] text-[#767676]">
                          <span className="h-2 w-2 rounded-full bg-[#767676]" />
                          {t("ui.modal.status_stopped")}
                        </span>
                      ) : item.state === "ERROR" ? (
                        <span className="plt-mono inline-flex items-center gap-1.5 text-[11px] text-[#ff4136]">
                          <span className="h-2 w-2 rounded-full bg-[#ff4136]" />
                          {t("ui.modal.status_error")}
                        </span>
                      ) : (
                        <span className="plt-mono inline-flex items-center gap-1.5 text-[11px] text-[#d4a017]">
                          <span className="relative flex h-2 w-2">
                            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[#d4a017] opacity-75" />
                            <span className="relative inline-flex h-2 w-2 rounded-full bg-[#d4a017]" />
                          </span>
                          {t("ui.modal.status_syncing")}
                        </span>
                      )}
                    </td>
                    <td className="plt-mono px-4 py-3 text-[#aaaaaa]">
                      {item.out_fps.toFixed(1)} FPS · {item.avg_algo_ms.toFixed(0)}ms
                    </td>
                    <td className="px-4 py-3">
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onJumpToService?.(displayService);
                        }}
                        className="plt-mono inline-flex items-center gap-1 rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-2 py-0.5 text-[11px] text-[#aaaaaa] hover:border-white hover:text-white"
                      >
                        {displayService}
                        <ArrowUpRight className="h-3 w-3" />
                      </button>
                    </td>
                    <td className="plt-mono px-4 py-3 text-[#aaaaaa]">{displayRulesCount}</td>
                    <td className="plt-mono max-w-[240px] truncate px-4 py-3 text-[11px] text-[#767676]">
                      {displayRtsp}
                    </td>
                    <td className="px-6 py-3 text-right">
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          setSelectedId(item.stream_id);
                        }}
                        className="inline-flex items-center gap-1 rounded-[3px] border border-[#aaaaaa]/30 px-2.5 py-1 text-[11px] text-[#aaaaaa] hover:border-white hover:text-white"
                      >
                        <SlidersHorizontal className="h-3 w-3" />
                        {t("ui.table.edit")}
                      </button>
                    </td>
                  </tr>
                );
              })}

              {newDraftIds.map((tempKey) => {
                const item = draftsById[tempKey];
                if (!item) return null;
                const active = selectedId === tempKey;
                return (
                  <tr
                    key={tempKey}
                    onClick={() => setSelectedId(tempKey)}
                    className={clsx(
                      "cursor-pointer border-b border-dashed border-[#3d8b68]/40 transition-colors",
                      active ? "bg-[#2b5945]/25" : "bg-[#2b5945]/10 hover:bg-[#2b5945]/20",
                    )}
                  >
                    <td className="plt-mono px-6 py-3 font-medium text-white">
                      <span className="inline-flex items-center gap-2 border-l-2 border-[#3d8b68] pl-2.5">
                        {item.stream_id}
                        <span className="rounded-[2px] border border-[#3d8b68]/60 bg-[#2b5945]/30 px-1 text-[9px] font-semibold text-[#9ad9bc]">
                          {t("ui.modal.new_badge")}
                        </span>
                      </span>
                    </td>
                    <td className="px-4 py-3 font-medium text-white">{item.name}</td>
                    <td className="plt-mono px-4 py-3 text-[#9ad9bc]">DRAFT</td>
                    <td className="plt-mono px-4 py-3 text-[#767676]">--</td>
                    <td className="plt-mono px-4 py-3 text-[#aaaaaa]">
                      {item.inference_service_id}
                    </td>
                    <td className="plt-mono px-4 py-3 text-[#aaaaaa]">{item.rules.length}</td>
                    <td className="plt-mono max-w-[240px] truncate px-4 py-3 text-[11px] text-[#767676]">
                      {item.rtsp_url}
                    </td>
                    <td className="px-6 py-3 text-right">
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          setSelectedId(tempKey);
                        }}
                        className="inline-flex items-center gap-1 rounded-[3px] border border-[#3d8b68] px-2.5 py-1 text-[11px] text-[#9ad9bc] hover:text-white"
                      >
                        <SlidersHorizontal className="h-3 w-3" />
                        {t("ui.table.edit")}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {/* 右侧 640px 滑出编辑抽屉（保留完整 4-Tab 表单） */}
        {selectedId && (
          <>
            <div
              onClick={() => setSelectedId("")}
              className="absolute inset-0 z-20 bg-black/45"
            />
            <aside className="absolute inset-y-0 right-0 z-30 flex w-full max-w-[640px] flex-col border-l border-[#aaaaaa]/35 bg-[#1e2124] shadow-[-12px_0_32px_rgba(0,0,0,0.65)]">
              <div className="flex items-center justify-between gap-3 border-b border-[#aaaaaa]/25 bg-[#141619] px-5 py-3.5">
                <div className="min-w-0">
                  <div className="truncate text-sm font-semibold text-white">
                    {draft.name || draft.stream_id}
                  </div>
                  <div className="plt-mono mt-0.5 text-[11px] text-[#767676]">
                    {draft.stream_id} · {draft.inference_service_id}
                  </div>
                </div>
                <button
                  type="button"
                  aria-label={t("ui.table.drawer_close")}
                  onClick={() => setSelectedId("")}
                  className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              {/* Tab 切换栏 */}
              <div className="flex items-center gap-1 border-b border-[#aaaaaa]/20 bg-[#141619] px-5 py-2">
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
                    onClick={() => setActiveTab(tab.id)}
                    className={clsx(
                      "plt-mono rounded-[3px] px-2.5 py-1.5 text-xs font-medium transition-colors",
                      activeTab === tab.id
                        ? "bg-white text-[#1e2124]"
                        : "text-[#aaaaaa] hover:bg-white/10 hover:text-white",
                    )}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>

              {/* 表单滚动区 */}
              <div className="flex-1 overflow-y-auto p-5 text-xs">
                {loadingConfig ? (
                  <div className="flex h-full items-center justify-center text-[#aaaaaa]">
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    {t("ui.modal.loading_config")}
                  </div>
                ) : (
                  <div className="space-y-4">
                  {/* Tab 1: 基础与拉流 */}
                  {activeTab === "ingest" && (
                    <>
                      <div className="grid grid-cols-2 gap-4">
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.stream_id_label")}
                          </label>
                          <input
                            value={draft.stream_id}
                            disabled={!isCreating}
                            onChange={(e) =>
                              setDraft({ ...draft, stream_id: e.target.value.trim() })
                            }
                            placeholder={t("ui.modal.stream_id_placeholder")}
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white disabled:opacity-50"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.camera_name_label")}
                          </label>
                          <input
                            value={draft.name}
                            onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                            placeholder={t("ui.modal.camera_name_placeholder")}
                            className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                      </div>

                      <div className="space-y-1">
                        <label className="block font-medium text-[#aaaaaa]">
                          {t("ui.modal.rtsp_url_label")}
                        </label>
                        <div className="flex gap-2">
                          <input
                            value={draft.rtsp_url}
                            onChange={(e) => setDraft({ ...draft, rtsp_url: e.target.value })}
                            placeholder="rtsp://admin:password@192.168.1.10:554/stream1"
                            className="plt-mono flex-1 rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                          <button
                            type="button"
                            disabled={probing || !draft.rtsp_url}
                            onClick={() => void handleProbe()}
                            className="inline-flex shrink-0 items-center gap-1.5 rounded-[4px] border border-[#aaaaaa]/45 bg-transparent px-3 py-1.5 font-medium text-white hover:border-white hover:bg-white/10 disabled:opacity-50"
                          >
                            {probing ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <Radio className="h-3.5 w-3.5" />
                            )}
                            {t("ui.modal.test_connection")}
                          </button>
                        </div>
                        {probeResult && (
                          <div
                            className={clsx(
                              "plt-mono mt-1.5 flex items-center gap-1.5 rounded-[2px] border px-2.5 py-1.5 text-[11px]",
                              probeResult.ok
                                ? "border-[#2b5945] bg-[#2b5945]/25 text-[#9ad9bc]"
                                : "border-[#ff4136]/50 bg-[#ff4136]/15 text-[#ff857e]",
                            )}
                          >
                            {probeResult.ok ? (
                              <>
                                <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-[#3d8b68]" />
                                {t("ui.modal.probe_ok", {
                                  width: probeResult.width ?? 0,
                                  height: probeResult.height ?? 0,
                                  fps: probeResult.fps ?? 0,
                                  codec: probeResult.codec ?? "unknown",
                                })}
                              </>
                            ) : (
                              <>
                                <XCircle className="h-3.5 w-3.5 shrink-0 text-[#ff4136]" />
                                {t("ui.modal.probe_fail", { error: probeResult.error ?? "" })}
                              </>
                            )}
                          </div>
                        )}
                      </div>

                      <div className="grid grid-cols-3 gap-4">
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.target_fps_label")}
                          </label>
                          <input
                            type="number"
                            min={1}
                            max={60}
                            value={draft.target_fps}
                            onChange={(e) =>
                              setDraft({ ...draft, target_fps: Number(e.target.value) || 12 })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.transport_label")}
                          </label>
                          <select
                            value={draft.transport}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                transport: e.target.value as "tcp" | "udp",
                              })
                            }
                            className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          >
                            <option value="tcp">{t("ui.modal.transport_tcp")}</option>
                            <option value="udp">UDP</option>
                          </select>
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.read_timeout_label")}
                          </label>
                          <input
                            type="number"
                            min={1}
                            max={60}
                            step={0.5}
                            value={draft.read_timeout_sec}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                read_timeout_sec: Number(e.target.value) || 5,
                              })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                      </div>

                      <div className="space-y-2 rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] p-3">
                        <div className="flex items-center justify-between">
                          <span className="font-medium text-white">
                            {t("ui.modal.resolution_title")}
                          </span>
                          <div className="flex gap-1">
                            {RESOLUTION_PRESETS.map((p) => (
                              <button
                                key={p.label}
                                type="button"
                                onClick={() => setDraft({ ...draft, width: p.w, height: p.h })}
                                className="plt-mono rounded-[2px] border border-[#aaaaaa]/25 bg-[#1e2124] px-2 py-0.5 text-[10px] text-[#aaaaaa] hover:border-white hover:text-white"
                              >
                                {p.label}
                              </button>
                            ))}
                          </div>
                        </div>
                        <div className="grid grid-cols-3 gap-3">
                          <input
                            type="number"
                            value={draft.width ?? ""}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                width: e.target.value ? Number(e.target.value) : null,
                              })
                            }
                            placeholder={t("ui.modal.width_placeholder")}
                            className="plt-mono rounded-[4px] border border-[#aaaaaa]/30 bg-[#1e2124] px-2.5 py-1.5 text-white outline-none focus:border-white"
                          />
                          <input
                            type="number"
                            value={draft.height ?? ""}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                height: e.target.value ? Number(e.target.value) : null,
                              })
                            }
                            placeholder={t("ui.modal.height_placeholder")}
                            className="plt-mono rounded-[4px] border border-[#aaaaaa]/30 bg-[#1e2124] px-2.5 py-1.5 text-white outline-none focus:border-white"
                          />
                          <select
                            value={draft.aspect_mode}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                aspect_mode: e.target.value as StreamItemConfig["aspect_mode"],
                              })
                            }
                            className="rounded-[4px] border border-[#aaaaaa]/30 bg-[#1e2124] px-2.5 py-1.5 text-white outline-none focus:border-white"
                          >
                            <option value="letterbox">{t("ui.modal.aspect_letterbox")}</option>
                            <option value="keep">{t("ui.modal.aspect_keep")}</option>
                            <option value="center_crop">{t("ui.modal.aspect_center_crop")}</option>
                            <option value="stretch">{t("ui.modal.aspect_stretch")}</option>
                          </select>
                        </div>
                      </div>

                      <label className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2.5">
                        <div>
                          <div className="font-medium text-white">
                            {t("ui.modal.enable_stream_title")}
                          </div>
                          <div className="text-[11px] text-[#767676]">
                            {t("ui.modal.enable_stream_desc")}
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={draft.enabled}
                          onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })}
                          className="h-4 w-4 accent-[#2b5945]"
                        />
                      </label>
                    </>
                  )}

                  {/* Tab 2: 断连重试 */}
                  {activeTab === "reconnect" && (
                    <div className="space-y-4">
                      <label className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2.5">
                        <div>
                          <div className="font-medium text-white">
                            {t("ui.modal.infinite_retry_title")}
                          </div>
                          <div className="text-[11px] text-[#767676]">
                            {t("ui.modal.infinite_retry_desc")}
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={draft.reconnect.max_retries < 0}
                          onChange={(e) =>
                            setDraft({
                              ...draft,
                              reconnect: {
                                ...draft.reconnect,
                                max_retries: e.target.checked ? -1 : 10,
                              },
                            })
                          }
                          className="h-4 w-4 accent-[#2b5945]"
                        />
                      </label>

                      {draft.reconnect.max_retries >= 0 && (
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.max_retries_label")}
                          </label>
                          <input
                            type="number"
                            min={0}
                            value={draft.reconnect.max_retries}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                reconnect: {
                                  ...draft.reconnect,
                                  max_retries: Math.max(0, Number(e.target.value) || 0),
                                },
                              })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                      )}

                      <div className="grid grid-cols-3 gap-4">
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.base_delay_label")}
                          </label>
                          <input
                            type="number"
                            min={0.5}
                            step={0.5}
                            value={draft.reconnect.base_delay_sec}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                reconnect: {
                                  ...draft.reconnect,
                                  base_delay_sec: Number(e.target.value) || 1,
                                },
                              })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.max_delay_label")}
                          </label>
                          <input
                            type="number"
                            min={1}
                            value={draft.reconnect.max_delay_sec}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                reconnect: {
                                  ...draft.reconnect,
                                  max_delay_sec: Number(e.target.value) || 30,
                                },
                              })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.backoff_factor_label")}
                          </label>
                          <input
                            type="number"
                            min={1}
                            step={0.5}
                            value={draft.reconnect.backoff_factor}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                reconnect: {
                                  ...draft.reconnect,
                                  backoff_factor: Number(e.target.value) || 2,
                                },
                              })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Tab 3: 推流与编码 */}
                  {activeTab === "publish" && (
                    <div className="space-y-4">
                      <label className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2.5">
                        <div>
                          <div className="font-medium text-white">
                            {t("ui.modal.enable_publish_title")}
                          </div>
                          <div className="text-[11px] text-[#767676]">
                            {t("ui.modal.enable_publish_desc")}
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={draft.publish_enabled}
                          onChange={(e) =>
                            setDraft({ ...draft, publish_enabled: e.target.checked })
                          }
                          className="h-4 w-4 accent-[#2b5945]"
                        />
                      </label>

                      <div className="grid grid-cols-3 gap-4">
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.publish_fps_label")}
                          </label>
                          <input
                            type="number"
                            min={1}
                            max={60}
                            value={draft.publish_fps}
                            onChange={(e) =>
                              setDraft({ ...draft, publish_fps: Number(e.target.value) || 12 })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.publish_width_label")}
                          </label>
                          <input
                            type="number"
                            step={2}
                            value={draft.publish_width}
                            onChange={(e) =>
                              setDraft({ ...draft, publish_width: Number(e.target.value) || 1280 })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.publish_height_label")}
                          </label>
                          <input
                            type="number"
                            step={2}
                            value={draft.publish_height}
                            onChange={(e) =>
                              setDraft({ ...draft, publish_height: Number(e.target.value) || 720 })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                      </div>

                      <div className="grid grid-cols-2 gap-4">
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.publish_bitrate_label")}
                          </label>
                          <input
                            value={draft.publish_bitrate}
                            onChange={(e) =>
                              setDraft({ ...draft, publish_bitrate: e.target.value })
                            }
                            placeholder={t("ui.modal.publish_bitrate_placeholder")}
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            {t("ui.modal.encoder_label")}
                            {meta?.recommended_encoder && (
                              <span className="plt-mono ml-2 font-normal text-[#3d8b68]">
                                {t("ui.modal.encoder_recommended", {
                                  encoder: meta.recommended_encoder,
                                })}
                              </span>
                            )}
                          </label>
                          <select
                            value={draft.publish_encoder}
                            onChange={(e) =>
                              setDraft({ ...draft, publish_encoder: e.target.value })
                            }
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          >
                            {(meta?.encoders ?? ["auto", "libx264", "h264_nvenc"]).map((enc) => (
                              <option key={enc} value={enc}>
                                {enc === "auto" ? t("ui.modal.encoder_auto") : enc}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Tab 4: 绑定推理服务实例 + 单流后处理规则链（自动按服务 output_mode 过滤防呆） */}
                  {activeTab === "inference" && (
                    <div className="space-y-4">
                      <div className="space-y-1.5">
                        <label className="block font-medium text-[#aaaaaa]">
                          {t("ui.modal.inference_label")}
                        </label>
                        <select
                          value={draft.inference_service_id}
                          onChange={(e) =>
                            setDraft({
                              ...draft,
                              inference_service_id: e.target.value,
                            })
                          }
                          className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-2 text-white outline-none focus:border-white"
                        >
                          {(meta?.inference_services ?? []).map((svc) => (
                            <option key={svc.service_id} value={svc.service_id}>
                              {svc.name} ({svc.service_id} ·{" "}
                              {(svc.output_mode ?? "json").toUpperCase()})
                            </option>
                          ))}
                        </select>
                        <p className="text-[11px] text-[#767676]">
                          {currentDriverMeta?.description
                            ? `${currentDriverMeta.description} · `
                            : ""}
                          {t("ui.modal.inference_service_hint")}
                        </p>
                      </div>

                      {/* 单流后处理规则链配置区 */}
                      <div className="rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619]/70 p-4">
                        <div className="mb-3 flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="text-xs font-semibold text-white">
                              {t("ui.modal.rules_section_title")}
                            </span>
                            {currentOutputMode && (
                              <span className="plt-mono rounded-[2px] border border-[#aaaaaa]/30 bg-[#1e2124] px-1.5 py-0 text-[10px] text-[#aaaaaa] uppercase">
                                {currentOutputMode}
                              </span>
                            )}
                          </div>
                          <button
                            type="button"
                            disabled={compatibleSingleRules.length === 0}
                            onClick={() => {
                              const firstRule = compatibleSingleRules[0]?.name;
                              if (!firstRule) return;
                              setDraft({
                                ...draft,
                                rules: [
                                  ...(draft.rules ?? []),
                                  { rule: firstRule, enabled: true, params: {} },
                                ],
                              });
                            }}
                            className="inline-flex items-center gap-1 rounded-[3px] border border-[#aaaaaa]/40 px-2 py-1 text-[11px] font-medium text-white hover:border-white hover:bg-white/10 disabled:opacity-40"
                          >
                            <Plus className="h-3 w-3" />
                            {t("ui.modal.rules_add")}
                          </button>
                        </div>

                        {(draft.rules ?? []).length === 0 ? (
                          <p className="py-2 text-[11px] text-[#767676]">
                            {t("ui.modal.rules_empty")}
                          </p>
                        ) : (
                          <div className="space-y-3">
                            {(draft.rules ?? []).map((binding, rIdx) => {
                              const ruleMeta = meta?.single_rules.find(
                                (r) => r.name === binding.rule,
                              );
                              const isIncompatible = Boolean(
                                currentOutputMode &&
                                  ruleMeta &&
                                  !ruleMeta.supported_modes.includes(currentOutputMode),
                              );
                              // 下拉选项仅列出兼容当前推理模式的规则（若当前已绑定的旧规则不兼容则保留以供辨识与切换）
                              const dropdownRules = isIncompatible && ruleMeta
                                ? [ruleMeta, ...compatibleSingleRules]
                                : compatibleSingleRules;
                              return (
                                <div
                                  key={rIdx}
                                  className={clsx(
                                    "space-y-2.5 rounded-[2px] border bg-[#1e2124] p-3",
                                    isIncompatible
                                      ? "border-[#ff4136]/70"
                                      : "border-[#aaaaaa]/25",
                                  )}
                                >
                                  <div className="flex flex-wrap items-center gap-2">
                                    <select
                                      value={binding.rule}
                                      onChange={(e) => {
                                        const nextRules = [...(draft.rules ?? [])];
                                        nextRules[rIdx] = {
                                          ...binding,
                                          rule: e.target.value,
                                          params: {},
                                        };
                                        setDraft({ ...draft, rules: nextRules });
                                      }}
                                      className="min-w-[180px] flex-1 rounded-[3px] border border-[#aaaaaa]/30 bg-[#141619] px-2.5 py-1 text-xs text-white outline-none focus:border-white"
                                    >
                                      {dropdownRules.map((rm) => (
                                        <option key={rm.name} value={rm.name}>
                                          {rm.label} ({rm.name})
                                        </option>
                                      ))}
                                    </select>
                                    <label className="inline-flex items-center gap-1.5 text-[11px] text-[#aaaaaa]">
                                      <input
                                        type="checkbox"
                                        checked={binding.enabled}
                                        onChange={(e) => {
                                          const nextRules = [...(draft.rules ?? [])];
                                          nextRules[rIdx] = {
                                            ...binding,
                                            enabled: e.target.checked,
                                          };
                                          setDraft({ ...draft, rules: nextRules });
                                        }}
                                        className="h-3.5 w-3.5 accent-[#2b5945]"
                                      />
                                      {t("ui.modal.rules_enabled")}
                                    </label>
                                    <button
                                      type="button"
                                      onClick={() => {
                                        const nextRules = (draft.rules ?? []).filter(
                                          (_, idx) => idx !== rIdx,
                                        );
                                        setDraft({ ...draft, rules: nextRules });
                                      }}
                                      className="rounded-[3px] border border-[#ff4136]/40 px-2 py-0.5 text-[11px] text-[#ff4136] hover:bg-[#ff4136]/15"
                                    >
                                      {t("ui.modal.rules_remove")}
                                    </button>
                                  </div>
                                  {isIncompatible && ruleMeta && currentOutputMode && (
                                    <div className="rounded-[2px] border border-[#ff4136]/50 bg-[#ff4136]/15 px-2.5 py-1.5 text-[11px] text-[#ff857e]">
                                      {t("ui.modal.rules_incompatible", {
                                        mode: currentOutputMode,
                                        supported: ruleMeta.supported_modes.join(" / "),
                                      })}
                                    </div>
                                  )}
                                  {ruleMeta?.description && (
                                    <p className="text-[11px] text-[#767676]">
                                      {ruleMeta.description}
                                    </p>
                                  )}
                                  <DynamicParamsForm
                                    schema={ruleMeta?.params_schema}
                                    value={binding.params}
                                    onChange={(nextParams) => {
                                      const nextRules = [...(draft.rules ?? [])];
                                      nextRules[rIdx] = { ...binding, params: nextParams };
                                      setDraft({ ...draft, rules: nextRules });
                                    }}
                                  />
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

              {/* 抽屉底部操作条 */}
              <div className="flex items-center justify-between gap-3 border-t border-[#aaaaaa]/25 bg-[#141619] px-5 py-3">
                <div className="min-w-0 flex-1 text-xs">
                  {feedback && (
                    <span
                      className={clsx(
                        "truncate",
                        feedback.type === "ok" ? "text-[#3d8b68]" : "text-[#ff4136]",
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
                    className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#ff4136]/50 bg-[#ff4136]/10 px-3 py-1.5 text-xs font-medium text-[#ff4136] hover:bg-[#ff4136]/20 disabled:opacity-50"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    {t("ui.modal.delete")}
                  </button>
                  <button
                    type="button"
                    disabled={saving || !draft.stream_id || !draft.rtsp_url}
                    onClick={() => void handleSave()}
                    className="inline-flex items-center gap-1.5 rounded-[4px] bg-white px-4 py-1.5 text-xs font-semibold text-[#1e2124] hover:bg-[#e6e6e6] disabled:opacity-50"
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
            </aside>
          </>
        )}
      </div>
    </div>
  );
}
