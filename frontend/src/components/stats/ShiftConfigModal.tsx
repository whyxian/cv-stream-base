import { Plus, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useI18n } from "../../i18n";
import { fetchShiftConfigs, updateShiftConfigs } from "../../sdk/api";
import type { ShiftSlot, StationShiftsConfig } from "../../types";

export interface ShiftConfigModalProps {
  open: boolean;
  apiBaseUrl: string;
  availableStations: string[];
  onClose: () => void;
  onSaved: () => void;
}

const DEFAULT_KEY = "_default";

function makeNewSlot(index: number, name: string): ShiftSlot {
  return {
    shift_id: `shift_${index + 1}`,
    name,
    start_time: "08:00",
    end_time: "20:00",
  };
}

/**
 * 班次配置弹窗：编辑全局默认班次（_default）及各工位专属覆盖班次。
 * 修改仅对新入库事件生效，历史事件班次快照冻结不变。
 */
export function ShiftConfigModal({
  open,
  apiBaseUrl,
  availableStations,
  onClose,
  onSaved,
}: ShiftConfigModalProps) {
  const { t } = useI18n();
  const [configs, setConfigs] = useState<StationShiftsConfig[]>([]);
  const [newStationId, setNewStationId] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setLoading(true);
    const controller = new AbortController();
    fetchShiftConfigs(apiBaseUrl, controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) setConfigs(items);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open, apiBaseUrl]);

  if (!open) return null;

  const updateSlot = (cfgIdx: number, slotIdx: number, field: keyof ShiftSlot, value: string) => {
    setConfigs((prev) =>
      prev.map((cfg, i) => {
        if (i !== cfgIdx) return cfg;
        const shifts = cfg.shifts.map((s, j) => (j === slotIdx ? { ...s, [field]: value } : s));
        return { ...cfg, shifts };
      }),
    );
  };

  const addSlot = (cfgIdx: number) => {
    setConfigs((prev) =>
      prev.map((cfg, i) =>
        i === cfgIdx
          ? {
              ...cfg,
              shifts: [
                ...cfg.shifts,
                makeNewSlot(
                  cfg.shifts.length,
                  t("ui.stats.shift_default_name", { index: cfg.shifts.length + 1 }),
                ),
              ],
            }
          : cfg,
      ),
    );
  };

  const removeSlot = (cfgIdx: number, slotIdx: number) => {
    setConfigs((prev) =>
      prev.map((cfg, i) => {
        if (i !== cfgIdx || cfg.shifts.length <= 1) return cfg;
        return { ...cfg, shifts: cfg.shifts.filter((_, j) => j !== slotIdx) };
      }),
    );
  };

  const addStationOverride = () => {
    const clean = newStationId.trim();
    if (!clean || clean === DEFAULT_KEY) return;
    if (configs.some((c) => c.station_id === clean)) return;
    setConfigs((prev) => [
      ...prev,
      {
        station_id: clean,
        shifts: [
          {
            shift_id: "day",
            name: t("ui.stats.shift_default_day"),
            start_time: "08:00",
            end_time: "20:00",
          },
          {
            shift_id: "night",
            name: t("ui.stats.shift_default_night"),
            start_time: "20:00",
            end_time: "08:00",
          },
        ],
      },
    ]);
    setNewStationId("");
  };

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    try {
      const saved = await updateShiftConfigs(apiBaseUrl, configs);
      setConfigs(saved);
      onSaved();
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return createPortal(
    <div
      className="plt-fade-in fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="plt-pop-in flex max-h-[85vh] w-full max-w-2xl flex-col rounded-sm border border-(--plt-hairline-strong) bg-(--plt-surface) shadow-2xl">
        <div className="flex items-center justify-between border-b border-(--plt-hairline) px-4 py-3">
          <h2 className="text-sm font-semibold text-white">{t("ui.stats.shift_modal_title")}</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("ui.common.close")}
            className="rounded-[3px] p-1 text-(--plt-silver) hover:bg-white/10 hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
          <p className="rounded-xs border border-(--plt-hairline) bg-(--plt-floor) px-3 py-2 text-[11px] leading-relaxed text-(--plt-silver)">
            {t("ui.stats.shift_default_hint")} {t("ui.stats.shift_overnight_hint")}
          </p>

          {error && (
            <div className="rounded-xs border border-(--plt-error)/50 bg-(--plt-error)/15 px-3 py-2 text-[11px] text-[#ff857e]">
              {error}
            </div>
          )}

          {configs.map((cfg, cfgIdx) => {
            const isDefault = cfg.station_id === DEFAULT_KEY;
            return (
              <div
                key={cfg.station_id}
                className="space-y-2 rounded-xs border border-(--plt-hairline) bg-(--plt-floor) p-3"
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span className="plt-mono font-semibold text-white">
                      {isDefault ? t("ui.stats.shift_default_label") : cfg.station_id}
                    </span>
                    {!isDefault && (
                      <span className="plt-mono rounded-xs border border-(--plt-hairline) px-1.5 py-0.5 text-[10px] text-(--plt-graphite)">
                        OVERRIDE
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => addSlot(cfgIdx)}
                      className="inline-flex items-center gap-1 rounded-[3px] border border-(--plt-hairline) px-2 py-1 text-[11px] text-(--plt-silver) hover:border-white hover:text-white"
                    >
                      <Plus className="h-3 w-3" />
                      {t("ui.stats.shift_add_slot")}
                    </button>
                    {!isDefault && (
                      <button
                        type="button"
                        onClick={() => setConfigs((prev) => prev.filter((_, i) => i !== cfgIdx))}
                        className="inline-flex items-center gap-1 rounded-[3px] border border-(--plt-error)/40 px-2 py-1 text-[11px] text-(--plt-error) hover:bg-(--plt-error)/15"
                      >
                        <Trash2 className="h-3 w-3" />
                        {t("ui.stats.shift_remove_station")}
                      </button>
                    )}
                  </div>
                </div>

                <div className="space-y-1.5">
                  {cfg.shifts.map((slot, slotIdx) => (
                    <div
                      key={`${cfg.station_id}-${slotIdx}`}
                      className="grid grid-cols-[1fr_1fr_92px_92px_28px] items-center gap-2"
                    >
                      <input
                        value={slot.shift_id}
                        onChange={(e) =>
                          updateSlot(cfgIdx, slotIdx, "shift_id", e.target.value.trim())
                        }
                        placeholder={t("ui.stats.shift_id_placeholder")}
                        className="plt-mono rounded-sm border border-(--plt-hairline) bg-(--plt-surface) px-2 py-1 text-white outline-none focus:border-white"
                      />
                      <input
                        value={slot.name}
                        onChange={(e) => updateSlot(cfgIdx, slotIdx, "name", e.target.value)}
                        placeholder={t("ui.stats.shift_name_placeholder")}
                        className="rounded-sm border border-(--plt-hairline) bg-(--plt-surface) px-2 py-1 text-white outline-none focus:border-white"
                      />
                      <input
                        value={slot.start_time}
                        onChange={(e) =>
                          updateSlot(cfgIdx, slotIdx, "start_time", e.target.value.trim())
                        }
                        placeholder="08:00"
                        className="plt-mono rounded-sm border border-(--plt-hairline) bg-(--plt-surface) px-2 py-1 text-white outline-none focus:border-white"
                      />
                      <input
                        value={slot.end_time}
                        onChange={(e) =>
                          updateSlot(cfgIdx, slotIdx, "end_time", e.target.value.trim())
                        }
                        placeholder="20:00"
                        className="plt-mono rounded-sm border border-(--plt-hairline) bg-(--plt-surface) px-2 py-1 text-white outline-none focus:border-white"
                      />
                      <button
                        type="button"
                        disabled={cfg.shifts.length <= 1}
                        onClick={() => removeSlot(cfgIdx, slotIdx)}
                        className="inline-flex h-7 w-7 items-center justify-center rounded-[3px] text-(--plt-graphite) hover:bg-white/10 hover:text-(--plt-error) disabled:opacity-30"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            );
          })}

          <div className="flex items-center gap-2 rounded-xs border border-dashed border-(--plt-hairline-strong) p-2.5">
            <input
              list="stats-station-suggestions"
              value={newStationId}
              onChange={(e) => setNewStationId(e.target.value)}
              placeholder={t("ui.stats.shift_station_placeholder")}
              className="plt-mono flex-1 rounded-sm border border-(--plt-hairline) bg-(--plt-floor) px-2.5 py-1.5 text-white outline-none focus:border-white"
            />
            <datalist id="stats-station-suggestions">
              {availableStations.map((sid) => (
                <option key={sid} value={sid} />
              ))}
            </datalist>
            <button
              type="button"
              onClick={addStationOverride}
              className="inline-flex items-center gap-1 rounded-sm border border-(--plt-hairline-strong) px-3 py-1.5 text-white hover:border-white hover:bg-white/10"
            >
              <Plus className="h-3.5 w-3.5" />
              {t("ui.stats.shift_add_station")}
            </button>
          </div>
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-(--plt-hairline) px-4 py-3">
          <button
            type="button"
            onClick={onClose}
            className="rounded-sm border border-(--plt-hairline-strong) px-3 py-1.5 text-xs text-(--plt-silver) hover:border-white hover:text-white"
          >
            {t("ui.common.cancel")}
          </button>
          <button
            type="button"
            disabled={loading || saving || configs.length === 0}
            onClick={() => void handleSave()}
            className="rounded-sm bg-white px-4 py-1.5 text-xs font-semibold text-(--plt-surface) hover:bg-[#e6e6e6] disabled:opacity-60"
          >
            {t("ui.stats.shift_save")}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
