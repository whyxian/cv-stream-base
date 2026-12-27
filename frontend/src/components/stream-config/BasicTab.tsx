import clsx from "clsx";
import { CheckCircle2, Loader2, Radio, XCircle } from "lucide-react";
import { useI18n } from "../../i18n";
import type { RtspProbeResult, StreamItemConfig } from "../../types";
import { ClearableNumberInput } from "./ClearableNumberInput";

const RESOLUTION_PRESETS = [
  { label: "720p (1280×720)", w: 1280, h: 720 },
  { label: "1080p (1920×1080)", w: 1920, h: 1080 },
  { label: "VGA (640×480)", w: 640, h: 480 },
];

export interface BasicTabProps {
  draft: StreamItemConfig;
  isCreating: boolean;
  probing: boolean;
  probeResult: RtspProbeResult | null;
  onChange: (next: StreamItemConfig) => void;
  onProbe: () => void;
}

/**
 * Tab 1: 摄像头基础信息与 RTSP 拉流参数表单（含连通性探测与分辨率预设）。
 */
export function BasicTab({
  draft,
  isCreating,
  probing,
  probeResult,
  onChange,
  onProbe,
}: BasicTabProps) {
  const { t } = useI18n();

  return (
    <>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <div className="space-y-1">
          <label htmlFor="basic-stream-id" className="block font-medium text-(--plt-silver)">
            {t("ui.modal.stream_id_label")}
          </label>
          <input
            id="basic-stream-id"
            value={draft.stream_id}
            disabled={!isCreating}
            onChange={(e) => onChange({ ...draft, stream_id: e.target.value.trim() })}
            placeholder={t("ui.modal.stream_id_placeholder")}
            className="plt-mono w-full rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white disabled:opacity-50"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="basic-station-id" className="block font-medium text-(--plt-silver)">
            {t("ui.modal.station_id_label")}
          </label>
          <input
            id="basic-station-id"
            value={draft.station_id ?? ""}
            onChange={(e) => onChange({ ...draft, station_id: e.target.value.trim() })}
            placeholder={t("ui.modal.station_id_placeholder")}
            className="plt-mono w-full rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="basic-camera-name" className="block font-medium text-(--plt-silver)">
            {t("ui.modal.camera_name_label")}
          </label>
          <input
            id="basic-camera-name"
            value={draft.name}
            onChange={(e) => onChange({ ...draft, name: e.target.value })}
            placeholder={t("ui.modal.camera_name_placeholder")}
            className="w-full rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          />
        </div>
      </div>

      <div className="space-y-1">
        <label htmlFor="basic-rtsp-url" className="block font-medium text-(--plt-silver)">
          {t("ui.modal.rtsp_url_label")}
        </label>
        <div className="flex gap-2">
          <input
            id="basic-rtsp-url"
            value={draft.rtsp_url}
            onChange={(e) => onChange({ ...draft, rtsp_url: e.target.value })}
            placeholder="rtsp://admin:password@192.168.1.10:554/stream1"
            className="plt-mono flex-1 rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          />
          <button
            type="button"
            disabled={probing || !draft.rtsp_url}
            onClick={onProbe}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-sm border border-(--plt-hairline-strong) bg-transparent px-3 py-1.5 font-medium text-(--plt-ink-on-dark) hover:border-white hover:bg-white/10 disabled:opacity-50"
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
              "plt-mono mt-1.5 flex items-center gap-1.5 rounded-xs border px-2.5 py-1.5 text-[11px]",
              probeResult.ok
                ? "border-(--plt-accent) bg-(--plt-accent)/25 text-[#9ad9bc]"
                : "border-(--plt-error)/50 bg-(--plt-error)/15 text-[#ff857e]",
            )}
          >
            {probeResult.ok ? (
              <>
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-(--plt-accent-bright)" />
                {t("ui.modal.probe_ok", {
                  width: probeResult.width ?? 0,
                  height: probeResult.height ?? 0,
                  fps: probeResult.fps ?? 0,
                  codec: probeResult.codec ?? "unknown",
                })}
              </>
            ) : (
              <>
                <XCircle className="h-3.5 w-3.5 shrink-0 text-(--plt-error)" />
                {t("ui.modal.probe_fail", { error: probeResult.error ?? "" })}
              </>
            )}
          </div>
        )}
      </div>

      <div className="grid grid-cols-3 gap-4">
        <div className="space-y-1">
          <label htmlFor="basic-target-fps" className="block font-medium text-(--plt-silver)">
            {t("ui.modal.target_fps_label")}
          </label>
          <ClearableNumberInput
            id="basic-target-fps"
            min={1}
            max={60}
            value={draft.target_fps}
            fallbackValue={12}
            onChangeValue={(next) => onChange({ ...draft, target_fps: next })}
            className="plt-mono w-full rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="basic-transport" className="block font-medium text-(--plt-silver)">
            {t("ui.modal.transport_label")}
          </label>
          <select
            id="basic-transport"
            value={draft.transport}
            onChange={(e) =>
              onChange({
                ...draft,
                transport: e.target.value as "tcp" | "udp",
              })
            }
            className="w-full rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          >
            <option value="tcp">{t("ui.modal.transport_tcp")}</option>
            <option value="udp">UDP</option>
          </select>
        </div>
        <div className="space-y-1">
          <label htmlFor="basic-read-timeout" className="block font-medium text-(--plt-silver)">
            {t("ui.modal.read_timeout_label")}
          </label>
          <ClearableNumberInput
            id="basic-read-timeout"
            min={1}
            max={60}
            step={0.5}
            value={draft.read_timeout_sec}
            fallbackValue={5}
            onChangeValue={(next) => onChange({ ...draft, read_timeout_sec: next })}
            className="plt-mono w-full rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-3 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          />
        </div>
      </div>

      <div className="space-y-2 rounded-xs border border-(--plt-hairline) bg-(--plt-floor) p-3">
        <div className="flex items-center justify-between">
          <span className="font-medium text-(--plt-ink-on-dark)">
            {t("ui.modal.resolution_title")}
          </span>
          <div className="flex gap-1">
            {RESOLUTION_PRESETS.map((p) => (
              <button
                key={p.label}
                type="button"
                onClick={() => onChange({ ...draft, width: p.w, height: p.h })}
                className="plt-mono rounded-xs border border-(--plt-hairline) bg-(--plt-surface) px-2 py-0.5 text-[10px] text-(--plt-silver) hover:border-white hover:text-white"
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <input
            type="number"
            aria-label={t("ui.modal.width_placeholder")}
            value={draft.width ?? ""}
            onChange={(e) =>
              onChange({
                ...draft,
                width: e.target.value ? Number(e.target.value) : null,
              })
            }
            placeholder={t("ui.modal.width_placeholder")}
            className="plt-mono rounded-sm border border-(--plt-hairline) bg-(--plt-surface) px-2.5 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          />
          <input
            type="number"
            aria-label={t("ui.modal.height_placeholder")}
            value={draft.height ?? ""}
            onChange={(e) =>
              onChange({
                ...draft,
                height: e.target.value ? Number(e.target.value) : null,
              })
            }
            placeholder={t("ui.modal.height_placeholder")}
            className="plt-mono rounded-sm border border-(--plt-hairline) bg-(--plt-surface) px-2.5 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          />
          <select
            aria-label={t("ui.modal.resolution_title")}
            value={draft.aspect_mode}
            onChange={(e) =>
              onChange({
                ...draft,
                aspect_mode: e.target.value as StreamItemConfig["aspect_mode"],
              })
            }
            className="rounded-sm border border-(--plt-hairline) bg-(--plt-surface) px-2.5 py-1.5 text-(--plt-ink-on-dark) outline-none focus:border-white"
          >
            <option value="letterbox">{t("ui.modal.aspect_letterbox")}</option>
            <option value="keep">{t("ui.modal.aspect_keep")}</option>
            <option value="center_crop">{t("ui.modal.aspect_center_crop")}</option>
            <option value="stretch">{t("ui.modal.aspect_stretch")}</option>
          </select>
        </div>
      </div>

      <label className="flex items-center justify-between rounded-xs border border-(--plt-hairline) bg-(--plt-floor) px-3 py-2.5">
        <div>
          <div className="font-medium text-(--plt-ink-on-dark)">
            {t("ui.modal.enable_stream_title")}
          </div>
          <div className="text-[11px] text-(--plt-graphite)">
            {t("ui.modal.enable_stream_desc")}
          </div>
        </div>
        <input
          type="checkbox"
          checked={draft.enabled}
          onChange={(e) => onChange({ ...draft, enabled: e.target.checked })}
          className="h-4 w-4 accent-(--plt-accent)"
        />
      </label>
    </>
  );
}
