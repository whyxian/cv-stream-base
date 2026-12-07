import { useState } from "react";
import { useI18n } from "../i18n";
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
 * 基于后端 JSON Schema 自动渲染算法适配器专属参数表单（Palantir 战术暗色规范）。
 * 新项目在后端新增 Pydantic 参数类后，前端无需改代码即可自动获得对应输入控件。
 */
export function DynamicParamsForm({ schema, value, onChange }: DynamicParamsFormProps) {
  const { t } = useI18n();
  const properties = schema?.properties ?? {};
  const keys = Object.keys(properties);
  const [rawJsonError, setRawJsonError] = useState(false);

  // 1) 兜底降级：后端适配器未声明任何 JSON Schema 属性时，退化为原始 JSON 编辑器并实时校验语法
  if (keys.length === 0) {
    return (
      <div className="space-y-1.5">
        <label className="block text-xs font-medium text-[#aaaaaa]">
          {t("ui.modal.custom_params_json")}
        </label>
        <textarea
          rows={5}
          defaultValue={JSON.stringify(value ?? {}, null, 2)}
          onChange={(e) => {
            try {
              const parsed = JSON.parse(e.target.value) as Record<string, unknown>;
              setRawJsonError(false);
              onChange(parsed);
            } catch {
              setRawJsonError(true);
            }
          }}
          className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] p-2.5 text-xs text-white outline-none focus:border-white"
        />
        {rawJsonError && <p className="text-[11px] text-[#ff4136]">{t("ui.modal.invalid_json")}</p>}
      </div>
    );
  }

  const updateField = (key: string, fieldValue: unknown) => {
    onChange({ ...value, [key]: fieldValue });
  };

  // 2) 按 JSON Schema 字段定义依次映射为具体控件；未手动编辑过的字段回落到 Schema 的 default 默认值
  return (
    <div className="space-y-3">
      {keys.map((key) => {
        const prop = properties[key];
        const current = value[key] !== undefined ? value[key] : prop.default;
        const label = prop.title || key;

        // 2.1) 布尔型 -> 复选开关
        if (prop.type === "boolean") {
          return (
            <label
              key={key}
              className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2"
            >
              <div>
                <div className="text-xs font-medium text-white">{label}</div>
                {prop.description && (
                  <div className="text-[11px] text-[#767676]">{prop.description}</div>
                )}
              </div>
              <input
                type="checkbox"
                checked={Boolean(current)}
                onChange={(e) => updateField(key, e.target.checked)}
                className="h-4 w-4 accent-[#2b5945]"
              />
            </label>
          );
        }

        // 2.2) 枚举型 -> 下拉单选框（优先于普通 string/number 匹配）
        if (prop.enum && prop.enum.length > 0) {
          return (
            <div key={key} className="space-y-1">
              <label className="block text-xs font-medium text-white">{label}</label>
              <select
                value={String(current ?? "")}
                onChange={(e) => updateField(key, e.target.value)}
                className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-2.5 py-1.5 text-xs text-white outline-none focus:border-white"
              >
                {prop.enum.map((opt) => (
                  <option key={String(opt)} value={String(opt)}>
                    {String(opt)}
                  </option>
                ))}
              </select>
              {prop.description && (
                <p className="text-[11px] text-[#767676]">{prop.description}</p>
              )}
            </div>
          );
        }

        // 2.3) 数值型 -> 数字输入（integer 步长 1，number 步长 0.1；忽略 NaN 避免用户清空输入框时写入非法值）
        if (prop.type === "integer" || prop.type === "number") {
          return (
            <div key={key} className="space-y-1">
              <label className="block text-xs font-medium text-white">{label}</label>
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
                className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-2.5 py-1.5 text-xs text-white outline-none focus:border-white"
              />
              {prop.description && (
                <p className="text-[11px] text-[#767676]">{prop.description}</p>
              )}
            </div>
          );
        }

        // 2.4) 数组/对象型 -> JSON 文本框，仅在失焦（onBlur）时解析提交，避免编辑中途括号未闭合时中断输入
        if (prop.type === "array" || prop.type === "object") {
          return (
            <div key={key} className="space-y-1">
              <label className="block text-xs font-medium text-white">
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
                className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] p-2 text-xs text-white outline-none focus:border-white"
              />
              {prop.description && (
                <p className="text-[11px] text-[#767676]">{prop.description}</p>
              )}
            </div>
          );
        }

        // 2.5) 字符串及其他未特化类型 -> 通用单行文本输入框
        return (
          <div key={key} className="space-y-1">
            <label className="block text-xs font-medium text-white">{label}</label>
            <input
              type="text"
              value={String(current ?? "")}
              onChange={(e) => updateField(key, e.target.value)}
              className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-2.5 py-1.5 text-xs text-white outline-none focus:border-white"
            />
            {prop.description && (
              <p className="text-[11px] text-[#767676]">{prop.description}</p>
            )}
          </div>
        );
      })}
    </div>
  );
}
