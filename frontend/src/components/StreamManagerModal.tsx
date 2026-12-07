import { useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Download,
  Loader2,
  Plus,
  Radio,
  Save,
  Settings2,
  Trash2,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import clsx from "clsx";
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

export interface StreamManagerModalProps {
  open: boolean;
  onClose: () => void;
}

type ConfigTab = "ingest" | "reconnect" | "publish" | "adapter";

const RESOLUTION_PRESETS = [
  { label: "720p (1280×720)", w: 1280, h: 720 },
  { label: "1080p (1920×1080)", w: 1920, h: 1080 },
  { label: "VGA (640×480)", w: 640, h: 480 },
];

// 生成新增摄像头时的默认配置草稿（默认 TCP 防花屏、无限指数退避重连、auto 自动选最优编码器）
function createDefaultDraft(index: number): StreamItemConfig {
  return {
    stream_id: `cam_${String(index).padStart(2, "0")}`,
    name: `${index}号工位摄像头`,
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
    adapter: "mock_json",
    adapter_params: {},
  };
}

/**
 * 全量视频流配置管理弹窗（Palantir Gotham 暗色战术风）：
 * 支持摄像头增删改查、RTSP 连通性探测、4 分组参数表单、动态算法参数 Schema 表单及批量导入导出。
 */
export function StreamManagerModal({ open, onClose }: StreamManagerModalProps) {
  const apiBaseUrl = useStreamStore((s) => s.apiBaseUrl);
  const streams = useStreamStore((s) => s.streams);
  const refreshStreams = useStreamStore((s) => s.refreshStreams);

  const [meta, setMeta] = useState<StreamsMeta | null>(null);
  const [selectedId, setSelectedId] = useState<string | "__new__">("__new__");
  const [activeTab, setActiveTab] = useState<ConfigTab>("ingest");
  const [draft, setDraft] = useState<StreamItemConfig>(() => createDefaultDraft(1));

  const [loadingConfig, setLoadingConfig] = useState(false);
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<RtspProbeResult | null>(null);
  const [feedback, setFeedback] = useState<{ type: "ok" | "err"; text: string } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // 1) 弹窗打开初始化：拉取后端元信息（可用编码器、已注册适配器及参数 Schema），并默认选中第一路流或进入新建态
  useEffect(() => {
    if (!open) return;
    setFeedback(null);
    setProbeResult(null);
    void (async () => {
      try {
        const m = await fetchStreamsMeta(apiBaseUrl);
        setMeta(m);
      } catch {
        // 忽略元信息加载错误，表单仍可降级运行
      }
    })();

    if (streams.length > 0) {
      setSelectedId(streams[0].stream_id);
    } else {
      setSelectedId("__new__");
      setDraft(createDefaultDraft(1));
    }
  }, [open, apiBaseUrl]); // eslint-disable-line react-hooks/exhaustive-deps

  // 2) 切换左侧流时同步加载右侧 4-Tab 草稿：新建态生成默认模板，已有流则拉取后端完整配置并清空旧探测/反馈
  useEffect(() => {
    if (!open) return;
    setProbeResult(null);
    setFeedback(null);

    if (selectedId === "__new__") {
      setDraft(createDefaultDraft(streams.length + 1));
      return;
    }

    setLoadingConfig(true);
    void (async () => {
      try {
        const cfg = await fetchStreamConfig(apiBaseUrl, selectedId);
        setDraft(cfg);
      } catch (err) {
        setFeedback({
          type: "err",
          text: err instanceof Error ? err.message : String(err),
        });
      } finally {
        setLoadingConfig(false);
      }
    })();
  }, [open, selectedId, apiBaseUrl]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!open) return null;

  const isCreating = selectedId === "__new__";
  const currentAdapterMeta = meta?.adapters.find((a) => a.name === draft.adapter);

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

  // 4) 保存配置并热生效：按新建/编辑分支落盘 SQLite 并触发后端热启停，完成后刷新全局流列表
  const handleSave = async () => {
    setSaving(true);
    setFeedback(null);
    try {
      if (isCreating) {
        await createStreamConfig(apiBaseUrl, draft);
        setSelectedId(draft.stream_id);
        setFeedback({ type: "ok", text: `已新增并热启动：${draft.name}` });
      } else {
        await updateStreamConfig(apiBaseUrl, draft.stream_id, draft);
        setFeedback({ type: "ok", text: `配置已保存并热生效：${draft.name}` });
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

  // 5) 删除摄像头并停止后端管线，刷新列表后切回新建态，避免草稿继续指向已删除的 stream_id
  const handleDelete = async () => {
    if (isCreating) return;
    setSaving(true);
    setFeedback(null);
    try {
      await deleteStreamConfig(apiBaseUrl, draft.stream_id);
      await refreshStreams();
      setSelectedId("__new__");
      setFeedback({ type: "ok", text: `已删除摄像头：${draft.stream_id}` });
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
      await refreshStreams();
      setFeedback({ type: "ok", text: `已批量导入 ${res.imported} 路摄像头配置并热生效` });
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
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4">
      <div className="flex h-[84vh] w-full max-w-5xl flex-col overflow-hidden rounded-[2px] border border-[#aaaaaa]/40 bg-[#1e2124] shadow-[0_4px_12px_rgba(0,0,0,0.5)]">
        {/* 弹窗顶栏 */}
        <div className="flex items-center justify-between border-b border-[#aaaaaa]/25 px-5 py-3">
          <div className="flex items-center gap-2.5">
            <span className="plt-mono text-[11px] text-[#767676]">/0.3</span>
            <Settings2 className="h-4 w-4 text-[#aaaaaa]" />
            <span className="text-sm font-semibold text-white">
              视频流全量配置中心（SQLite 热持久化）
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleExport()}
              className="inline-flex items-center gap-1 rounded-[4px] border border-[#aaaaaa]/35 bg-transparent px-2.5 py-1 text-xs text-[#aaaaaa] hover:border-white hover:text-white"
            >
              <Download className="h-3.5 w-3.5" />
              导出 JSON
            </button>
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex items-center gap-1 rounded-[4px] border border-[#aaaaaa]/35 bg-transparent px-2.5 py-1 text-xs text-[#aaaaaa] hover:border-white hover:text-white"
            >
              <Upload className="h-3.5 w-3.5" />
              导入 JSON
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
              onClick={onClose}
              className="rounded-[3px] p-1 text-[#aaaaaa] hover:bg-white/10 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* 主体左右两栏 */}
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* 左侧已配置流列表 */}
          <aside className="flex w-60 shrink-0 flex-col border-r border-[#aaaaaa]/20 bg-[#141619] p-3">
            <button
              type="button"
              onClick={() => setSelectedId("__new__")}
              className={clsx(
                "mb-3 inline-flex w-full items-center justify-center gap-1.5 rounded-[4px] px-3 py-2 text-xs font-semibold transition-colors",
                isCreating
                  ? "bg-white text-[#1e2124]"
                  : "border border-dashed border-[#aaaaaa]/40 text-white hover:border-white hover:bg-white/5",
              )}
            >
              <Plus className="h-3.5 w-3.5" />
              新增摄像头
            </button>

            <div className="flex-1 space-y-1.5 overflow-y-auto">
              {streams.map((item) => {
                const active = selectedId === item.stream_id;
                return (
                  <button
                    key={item.stream_id}
                    type="button"
                    onClick={() => setSelectedId(item.stream_id)}
                    className={clsx(
                      "w-full rounded-[2px] border px-3 py-2 text-left transition-colors",
                      active
                        ? "border-white bg-[#1e2124]"
                        : "border-[#aaaaaa]/20 bg-[#1e2124]/40 hover:border-[#aaaaaa]/50",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-medium text-white">
                        {item.name}
                      </span>
                      <span
                        className={clsx(
                          "h-2 w-2 shrink-0 rounded-full",
                          item.state === "RUNNING"
                            ? "bg-[#3d8b68]"
                            : item.enabled === false
                              ? "bg-[#767676]"
                              : "bg-[#d4a017]",
                        )}
                      />
                    </div>
                    <div className="plt-mono mt-0.5 truncate text-[10px] text-[#767676]">
                      {item.stream_id} / {item.adapter}
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>

          {/* 右侧 4-Tab 表单区：4 个分组共享同一份 draft 草稿状态，切 Tab 不丢失未保存修改 */}
          <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
            {/* Tab 切换栏 */}
            <div className="flex items-center gap-1 border-b border-[#aaaaaa]/20 bg-[#141619] px-5 py-2">
              {(
                [
                  { id: "ingest", label: "/01 基础与拉流" },
                  { id: "reconnect", label: "/02 断连重试" },
                  { id: "publish", label: "/03 推流与编码" },
                  { id: "adapter", label: "/04 算法与业务参数" },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveTab(tab.id)}
                  className={clsx(
                    "plt-mono rounded-[3px] px-3 py-1.5 text-xs font-medium transition-colors",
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
                  正在加载流配置...
                </div>
              ) : (
                <div className="space-y-4">
                  {/* Tab 1: 基础与拉流 */}
                  {activeTab === "ingest" && (
                    <>
                      <div className="grid grid-cols-2 gap-4">
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            流 ID（唯一标识）
                          </label>
                          <input
                            value={draft.stream_id}
                            disabled={!isCreating}
                            onChange={(e) =>
                              setDraft({ ...draft, stream_id: e.target.value.trim() })
                            }
                            placeholder="例如 cam_03"
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white disabled:opacity-50"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            摄像头显示名称
                          </label>
                          <input
                            value={draft.name}
                            onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                            placeholder="例如 3号工位-包装工序"
                            className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                      </div>

                      <div className="space-y-1">
                        <label className="block font-medium text-[#aaaaaa]">RTSP 视频流地址</label>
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
                            测试连接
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
                                连接成功：{probeResult.width}×{probeResult.height} @{" "}
                                {probeResult.fps} FPS（编码：{probeResult.codec}）
                              </>
                            ) : (
                              <>
                                <XCircle className="h-3.5 w-3.5 shrink-0 text-[#ff4136]" />
                                连接失败：{probeResult.error}
                              </>
                            )}
                          </div>
                        )}
                      </div>

                      <div className="grid grid-cols-3 gap-4">
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            目标采样帧率（FPS）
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
                          <label className="block font-medium text-[#aaaaaa]">传输协议</label>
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
                            <option value="tcp">TCP（推荐，防花屏）</option>
                            <option value="udp">UDP</option>
                          </select>
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            读流超时（秒）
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
                          <span className="font-medium text-white">目标分辨率与比例</span>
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
                            placeholder="宽（如 1280）"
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
                            placeholder="高（如 720）"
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
                            <option value="letterbox">letterbox（等比补黑边）</option>
                            <option value="keep">keep（等比不补边）</option>
                            <option value="center_crop">center_crop（居中裁剪）</option>
                            <option value="stretch">stretch（直接拉伸）</option>
                          </select>
                        </div>
                      </div>

                      <label className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2.5">
                        <div>
                          <div className="font-medium text-white">启用该路视频流</div>
                          <div className="text-[11px] text-[#767676]">
                            关闭后仅保存配置不占用拉流与编码资源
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
                          <div className="font-medium text-white">断连无限重试（推荐）</div>
                          <div className="text-[11px] text-[#767676]">
                            工业现场相机断网或重启后持续按指数退避重连，直到恢复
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
                          <label className="block font-medium text-[#aaaaaa]">最大重试次数</label>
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
                            初始重试间隔（秒）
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
                            最大重试间隔（秒）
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
                          <label className="block font-medium text-[#aaaaaa]">指数退避倍数</label>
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
                          <div className="font-medium text-white">开启 MediaMTX 实时推流</div>
                          <div className="text-[11px] text-[#767676]">
                            关闭后仅在后端跑算法和业务日志，不向前端推送实时画面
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
                          <label className="block font-medium text-[#aaaaaa]">推流帧率（FPS）</label>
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
                          <label className="block font-medium text-[#aaaaaa]">推流宽度（偶数）</label>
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
                          <label className="block font-medium text-[#aaaaaa]">推流高度（偶数）</label>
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
                          <label className="block font-medium text-[#aaaaaa]">目标码率</label>
                          <input
                            value={draft.publish_bitrate}
                            onChange={(e) =>
                              setDraft({ ...draft, publish_bitrate: e.target.value })
                            }
                            placeholder="例如 1.5M / 2M / 4M"
                            className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-1.5 text-white outline-none focus:border-white"
                          />
                        </div>
                        <div className="space-y-1">
                          <label className="block font-medium text-[#aaaaaa]">
                            H.264 编码器
                            {meta?.recommended_encoder && (
                              <span className="plt-mono ml-2 font-normal text-[#3d8b68]">
                                （探测推荐：{meta.recommended_encoder}）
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
                                {enc === "auto" ? "auto（自动探测最优编码器）" : enc}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Tab 4: 算法与动态业务参数（切换适配器时清空 adapter_params，防止旧适配器字段残留污染新 Schema） */}
                  {activeTab === "adapter" && (
                    <div className="space-y-4">
                      <div className="space-y-1">
                        <label className="block font-medium text-[#aaaaaa]">算法适配器</label>
                        <select
                          value={draft.adapter}
                          onChange={(e) =>
                            setDraft({
                              ...draft,
                              adapter: e.target.value,
                              adapter_params: {},
                            })
                          }
                          className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-3 py-2 text-white outline-none focus:border-white"
                        >
                          {(meta?.adapters ?? []).map((adp) => (
                            <option key={adp.name} value={adp.name}>
                              {adp.label} ({adp.name})
                            </option>
                          ))}
                        </select>
                        {currentAdapterMeta?.description && (
                          <p className="text-[11px] text-[#767676]">
                            {currentAdapterMeta.description}
                          </p>
                        )}
                      </div>

                      <div className="rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619]/70 p-4">
                        <div className="mb-3 text-xs font-semibold text-white">
                          适配器专属参数（由后端 Schema 自动生成）
                        </div>
                        <DynamicParamsForm
                          schema={currentAdapterMeta?.params_schema}
                          value={draft.adapter_params}
                          onChange={(next) => setDraft({ ...draft, adapter_params: next })}
                        />
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* 底部操作条 */}
            <div className="flex items-center justify-between gap-3 border-t border-[#aaaaaa]/20 bg-[#141619] px-5 py-3">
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
                {!isCreating && (
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleDelete()}
                    className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#ff4136]/50 bg-[#ff4136]/10 px-3 py-1.5 text-xs font-medium text-[#ff4136] hover:bg-[#ff4136]/20 disabled:opacity-50"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    删除
                  </button>
                )}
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
                  {isCreating ? "保存并热启动" : "保存并热生效"}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
