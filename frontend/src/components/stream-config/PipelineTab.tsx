import { useI18n } from "../../i18n";
import type { StreamItemConfig, StreamsMeta } from "../../types";
import { ClearableNumberInput } from "./ClearableNumberInput";

export interface PipelineTabProps {
  mode: "reconnect" | "publish";
  draft: StreamItemConfig;
  meta: StreamsMeta | null;
  onChange: (next: StreamItemConfig) => void;
}

/**
 * Tab 2 & Tab 3: 断连指数退避重试策略与推流编码参数配置。
 */
export function PipelineTab({ mode, draft, meta, onChange }: PipelineTabProps) {
  const { t } = useI18n();

  if (mode === "reconnect") {
    return (
      <div className="space-y-4">
        <label className="flex items-center justify-between rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-2.5">
          <div>
            <div className="font-medium text-[var(--plt-ink-on-dark)]">
              {t("ui.modal.infinite_retry_title")}
            </div>
            <div className="text-[11px] text-[var(--plt-graphite)]">
              {t("ui.modal.infinite_retry_desc")}
            </div>
          </div>
          <input
            type="checkbox"
            checked={draft.reconnect.max_retries < 0}
            onChange={(e) =>
              onChange({
                ...draft,
                reconnect: {
                  ...draft.reconnect,
                  max_retries: e.target.checked ? -1 : 10,
                },
              })
            }
            className="h-4 w-4 accent-[var(--plt-accent)]"
          />
        </label>

        {draft.reconnect.max_retries >= 0 && (
          <div className="space-y-1">
            <label
              htmlFor="pipe-max-retries"
              className="block font-medium text-[var(--plt-silver)]"
            >
              {t("ui.modal.max_retries_label")}
            </label>
            <ClearableNumberInput
              id="pipe-max-retries"
              min={0}
              value={draft.reconnect.max_retries}
              fallbackValue={0}
              onChangeValue={(next) =>
                onChange({
                  ...draft,
                  reconnect: {
                    ...draft.reconnect,
                    max_retries: next,
                  },
                })
              }
              className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
            />
          </div>
        )}

        <div className="grid grid-cols-3 gap-4">
          <div className="space-y-1">
            <label htmlFor="pipe-base-delay" className="block font-medium text-[var(--plt-silver)]">
              {t("ui.modal.base_delay_label")}
            </label>
            <ClearableNumberInput
              id="pipe-base-delay"
              min={0.5}
              step={0.5}
              value={draft.reconnect.base_delay_sec}
              fallbackValue={1}
              onChangeValue={(next) =>
                onChange({
                  ...draft,
                  reconnect: {
                    ...draft.reconnect,
                    base_delay_sec: next,
                  },
                })
              }
              className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="pipe-max-delay" className="block font-medium text-[var(--plt-silver)]">
              {t("ui.modal.max_delay_label")}
            </label>
            <ClearableNumberInput
              id="pipe-max-delay"
              min={1}
              value={draft.reconnect.max_delay_sec}
              fallbackValue={30}
              onChangeValue={(next) =>
                onChange({
                  ...draft,
                  reconnect: {
                    ...draft.reconnect,
                    max_delay_sec: next,
                  },
                })
              }
              className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
            />
          </div>
          <div className="space-y-1">
            <label
              htmlFor="pipe-backoff-factor"
              className="block font-medium text-[var(--plt-silver)]"
            >
              {t("ui.modal.backoff_factor_label")}
            </label>
            <ClearableNumberInput
              id="pipe-backoff-factor"
              min={1}
              step={0.5}
              value={draft.reconnect.backoff_factor}
              fallbackValue={2}
              onChangeValue={(next) =>
                onChange({
                  ...draft,
                  reconnect: {
                    ...draft.reconnect,
                    backoff_factor: next,
                  },
                })
              }
              className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
            />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <label className="flex items-center justify-between rounded-[2px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-2.5">
        <div>
          <div className="font-medium text-[var(--plt-ink-on-dark)]">
            {t("ui.modal.enable_publish_title")}
          </div>
          <div className="text-[11px] text-[var(--plt-graphite)]">
            {t("ui.modal.enable_publish_desc")}
          </div>
        </div>
        <input
          type="checkbox"
          checked={draft.publish_enabled}
          onChange={(e) => onChange({ ...draft, publish_enabled: e.target.checked })}
          className="h-4 w-4 accent-[var(--plt-accent)]"
        />
      </label>

      <div className="grid grid-cols-3 gap-4">
        <div className="space-y-1">
          <label htmlFor="pipe-publish-fps" className="block font-medium text-[var(--plt-silver)]">
            {t("ui.modal.publish_fps_label")}
          </label>
          <ClearableNumberInput
            id="pipe-publish-fps"
            min={1}
            max={60}
            value={draft.publish_fps}
            fallbackValue={12}
            onChangeValue={(next) => onChange({ ...draft, publish_fps: next })}
            className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
          />
        </div>
        <div className="space-y-1">
          <label
            htmlFor="pipe-publish-width"
            className="block font-medium text-[var(--plt-silver)]"
          >
            {t("ui.modal.publish_width_label")}
          </label>
          <ClearableNumberInput
            id="pipe-publish-width"
            min={16}
            max={7680}
            step={2}
            value={draft.publish_width}
            fallbackValue={1280}
            onChangeValue={(next) => onChange({ ...draft, publish_width: next })}
            className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
          />
        </div>
        <div className="space-y-1">
          <label
            htmlFor="pipe-publish-height"
            className="block font-medium text-[var(--plt-silver)]"
          >
            {t("ui.modal.publish_height_label")}
          </label>
          <ClearableNumberInput
            id="pipe-publish-height"
            min={16}
            max={7680}
            step={2}
            value={draft.publish_height}
            fallbackValue={720}
            onChangeValue={(next) => onChange({ ...draft, publish_height: next })}
            className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
          />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="space-y-1">
          <label
            htmlFor="pipe-publish-bitrate"
            className="block font-medium text-[var(--plt-silver)]"
          >
            {t("ui.modal.publish_bitrate_label")}
          </label>
          <input
            id="pipe-publish-bitrate"
            value={draft.publish_bitrate}
            onChange={(e) => onChange({ ...draft, publish_bitrate: e.target.value })}
            placeholder={t("ui.modal.publish_bitrate_placeholder")}
            className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="pipe-encoder" className="block font-medium text-[var(--plt-silver)]">
            {t("ui.modal.encoder_label")}
            {meta?.recommended_encoder && (
              <span className="plt-mono ml-2 font-normal text-[var(--plt-accent-bright)]">
                {t("ui.modal.encoder_recommended", {
                  encoder: meta.recommended_encoder,
                })}
              </span>
            )}
          </label>
          <select
            id="pipe-encoder"
            value={draft.publish_encoder}
            onChange={(e) => onChange({ ...draft, publish_encoder: e.target.value })}
            className="plt-mono w-full rounded-[4px] border border-[var(--plt-hairline)] bg-[var(--plt-floor)] px-3 py-1.5 text-[var(--plt-ink-on-dark)] outline-none focus:border-white"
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
  );
}
