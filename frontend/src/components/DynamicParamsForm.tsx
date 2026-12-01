import { useState } from "react";
import type { JsonSchemaProperty } from "../types";

export interface DynamicParamsFormProps {
  /** 后端适配器 Pydantic 自动生成的 JSON Schema */
  schema?: {
    properties?: Record<string, JsonSchemaProperty>;
    required?: string[];
  };
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
}

/**
 * 基于后端 JSON Schema 自动渲染算法适配器专属参数表单。
 * 新项目在后端新增 Pydantic 参数类后，前端无需改代码即可自动获得对应输入控件。
 */
export function DynamicParamsForm({ schema, value, onChange }: DynamicParamsFormProps) {
  const properties = schema?.properties ?? {};
  const keys = Object.keys(properties);
  const [rawJsonError, setRawJsonError] = useState<string | null>(null);

  if (keys.length === 0) {
    return (
      <div className="space-y-1.5">
        <label className="block text-xs font-medium text-slate-300">
          自定义算法参数（JSON）
        </label>
        <textarea
          rows={5}
          defaultValue={JSON.stringify(value ?? {}, null, 2)}
          onChange={(e) => {
            try {
              const parsed = JSON.parse(e.target.value) as Record<string, unknown>;
              setRawJsonError(null);
              onChange(parsed);
            } catch {
              setRawJsonError("JSON 格式无效，请检查括号与引号");
            }
          }}
          className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 font-mono text-xs text-slate-200 outline-none focus:border-sky-500"
        />
        {rawJsonError && <p className="text-[11px] text-rose-400">{rawJsonError}</p>}
      </div>
    );
  }

  const updateField = (key: string, fieldValue: unknown) => {
    onChange({ ...value, [key]: fieldValue });
  };

  return (
    <div className="space-y-3">
      {keys.map((key) => {
        const prop = properties[key];
        const current = value[key] !== undefined ? value[key] : prop.default;
        const label = prop.title || key;

        if (prop.type === "boolean") {
          return (
            <label
              key={key}
              className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2"
            >
              <div>
                <div className="text-xs font-medium text-slate-200">{label}</div>
                {prop.description && (
                  <div className="text-[11px] text-slate-400">{prop.description}</div>
                )}
              </div>
              <input
                type="checkbox"
                checked={Boolean(current)}
                onChange={(e) => updateField(key, e.target.checked)}
                className="h-4 w-4 accent-sky-500"
              />
            </label>
          );
        }

        if (prop.enum && prop.enum.length > 0) {
          return (
            <div key={key} className="space-y-1">
              <label className="block text-xs font-medium text-slate-200">{label}</label>
              <select
                value={String(current ?? "")}
                onChange={(e) => updateField(key, e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 outline-none focus:border-sky-500"
              >
                {prop.enum.map((opt) => (
                  <option key={String(opt)} value={String(opt)}>
                    {String(opt)}
                  </option>
                ))}
              </select>
              {prop.description && (
                <p className="text-[11px] text-slate-400">{prop.description}</p>
              )}
            </div>
          );
        }

        if (prop.type === "integer" || prop.type === "number") {
          return (
            <div key={key} className="space-y-1">
              <label className="block text-xs font-medium text-slate-200">{label}</label>
              <input
                type="number"
                step={prop.type === "integer" ? 1 : 0.1}
                min={prop.minimum}
                max={prop.maximum}
                value={current !== undefined && current !== null ? Number(current) : ""}
                onChange={(e) => {
                  const num =
                    prop.type === "integer"
                      ? parseInt(e.target.value, 10)
                      : parseFloat(e.target.value);
                  if (!Number.isNaN(num)) {
                    updateField(key, num);
                  }
                }}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 outline-none focus:border-sky-500"
              />
              {prop.description && (
                <p className="text-[11px] text-slate-400">{prop.description}</p>
              )}
            </div>
          );
        }

        if (prop.type === "array" || prop.type === "object") {
          return (
            <div key={key} className="space-y-1">
              <label className="block text-xs font-medium text-slate-200">
                {label}（JSON）
              </label>
              <textarea
                rows={3}
                defaultValue={JSON.stringify(current ?? (prop.type === "array" ? [] : {}), null, 2)}
                onBlur={(e) => {
                  try {
                    updateField(key, JSON.parse(e.target.value));
                  } catch {
                    // 失焦时若 JSON 不合法则保持原值
                  }
                }}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2 font-mono text-xs text-slate-100 outline-none focus:border-sky-500"
              />
              {prop.description && (
                <p className="text-[11px] text-slate-400">{prop.description}</p>
              )}
            </div>
          );
        }

        return (
          <div key={key} className="space-y-1">
            <label className="block text-xs font-medium text-slate-200">{label}</label>
            <input
              type="text"
              value={String(current ?? "")}
              onChange={(e) => updateField(key, e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 outline-none focus:border-sky-500"
            />
            {prop.description && (
              <p className="text-[11px] text-slate-400">{prop.description}</p>
            )}
          </div>
        );
      })}
    </div>
  );
}
