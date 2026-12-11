import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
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
  onValidationChange?: (hasError: boolean) => void;
}

interface NumericFieldInputProps {
  id?: string;
  prop: JsonSchemaProperty;
  current: unknown;
  onCommit: (num: number) => void;
}

function formatNumericVal(v: unknown): string {
  return v !== undefined && v !== null ? String(v) : "";
}

function NumericFieldInput({ id, prop, current, onCommit }: NumericFieldInputProps) {
  const [draft, setDraft] = useState<string>(() => formatNumericVal(current));
  const lastExternalRef = useRef<string>(formatNumericVal(current));

  useEffect(() => {
    const nextExternal = formatNumericVal(current);
    if (nextExternal !== lastExternalRef.current) {
      lastExternalRef.current = nextExternal;
      setDraft(nextExternal);
    }
  }, [current]);

  return (
    <input
      id={id}
      type="number"
      step={prop.type === "integer" ? 1 : 0.1}
      min={prop.minimum}
      max={prop.maximum}
      value={draft}
      onChange={(e) => {
        const nextText = e.target.value;
        setDraft(nextText);
        if (nextText.trim() === "") return;
        const num = prop.type === "integer" ? parseInt(nextText, 10) : parseFloat(nextText);
        if (!Number.isNaN(num)) {
          lastExternalRef.current = String(num);
          onCommit(num);
        }
      }}
      onBlur={() => {
        if (draft.trim() === "") {
          const fallback = formatNumericVal(current);
          setDraft(fallback);
        }
      }}
      className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-2.5 py-1.5 text-xs text-white outline-none focus:border-white"
    />
  );
}

interface JsonFieldTextareaProps {
  id?: string;
  value: unknown;
  rows: number;
  errorLabel: string;
  requireObject?: boolean;
  onCommit: (parsed: unknown) => void;
  onErrorChange?: (hasError: boolean) => void;
}

function JsonFieldTextarea({
  id,
  value,
  rows,
  errorLabel,
  requireObject = false,
  onCommit,
  onErrorChange,
}: JsonFieldTextareaProps) {
  const serialized = useMemo(() => JSON.stringify(value, null, 2), [value]);
  const [draft, setDraft] = useState<string>(serialized);
  const [hasError, setHasError] = useState(false);
  const lastCommittedRef = useRef<string>(serialized);
  const onErrorChangeRef = useRef(onErrorChange);
  onErrorChangeRef.current = onErrorChange;

  useEffect(() => {
    if (serialized !== lastCommittedRef.current) {
      lastCommittedRef.current = serialized;
      setDraft(serialized);
      setHasError(false);
      onErrorChangeRef.current?.(false);
    }
  }, [serialized]);

  useEffect(() => {
    return () => {
      onErrorChangeRef.current?.(false);
    };
  }, []);

  return (
    <div className="space-y-1">
      <textarea
        id={id}
        rows={rows}
        value={draft}
        onChange={(e) => {
          const nextText = e.target.value;
          setDraft(nextText);
          try {
            const parsed: unknown = JSON.parse(nextText);
            if (
              requireObject &&
              (parsed === null || typeof parsed !== "object" || Array.isArray(parsed))
            ) {
              setHasError(true);
              onErrorChangeRef.current?.(true);
              return;
            }
            lastCommittedRef.current = JSON.stringify(parsed, null, 2);
            setHasError(false);
            onErrorChangeRef.current?.(false);
            onCommit(parsed);
          } catch {
            setHasError(true);
            onErrorChangeRef.current?.(true);
          }
        }}
        className="plt-mono w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] p-2.5 text-xs text-white outline-none focus:border-white"
      />
      {hasError && <p className="text-[11px] text-[#ff4136]">{errorLabel}</p>}
    </div>
  );
}

/**
 * 基于后端 JSON Schema 自动渲染算法适配器专属参数表单（Palantir 战术暗色规范）。
 * 新项目在后端新增 Pydantic 参数类后，前端无需改代码即可自动获得对应输入控件。
 */
export function DynamicParamsForm({
  schema,
  value,
  onChange,
  onValidationChange,
}: DynamicParamsFormProps) {
  const { t } = useI18n();
  const baseId = useId();
  const properties = schema?.properties ?? {};
  const requiredSet = new Set(schema?.required ?? []);
  const keys = Object.keys(properties);
  const [jsonErrors, setJsonErrors] = useState<Record<string, boolean>>({});
  const onValidationChangeRef = useRef(onValidationChange);
  onValidationChangeRef.current = onValidationChange;

  const handleFieldError = useCallback((fieldKey: string, hasErr: boolean) => {
    setJsonErrors((prev) => {
      if (Boolean(prev[fieldKey]) === hasErr) return prev;
      return { ...prev, [fieldKey]: hasErr };
    });
  }, []);

  useEffect(() => {
    onValidationChangeRef.current?.(Object.values(jsonErrors).some(Boolean));
  }, [jsonErrors]);

  // 1) 兜底降级：后端适配器未声明任何 JSON Schema 属性时，退化为受控原始 JSON 编辑器并实时校验语法
  if (keys.length === 0) {
    const jsonId = `${baseId}-raw-json`;
    return (
      <div className="space-y-1.5">
        <label htmlFor={jsonId} className="block text-xs font-medium text-[#aaaaaa]">
          {t("ui.modal.custom_params_json")}
        </label>
        <JsonFieldTextarea
          id={jsonId}
          value={value ?? {}}
          rows={5}
          requireObject
          errorLabel={t("ui.modal.invalid_json")}
          onCommit={(parsed) => onChange(parsed as Record<string, unknown>)}
          onErrorChange={(err) => handleFieldError("__raw__", err)}
        />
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
        const isRequired = requiredSet.has(key);
        const fieldId = `${baseId}-${key}`;
        const requiredMark = isRequired ? (
          <span className="ml-1 text-[var(--plt-error)]" aria-hidden="true">
            *
          </span>
        ) : null;

        // 2.1) 布尔型 -> 复选开关
        if (prop.type === "boolean") {
          return (
            <label
              key={key}
              className="flex items-center justify-between rounded-[2px] border border-[#aaaaaa]/25 bg-[#141619] px-3 py-2"
            >
              <div>
                <div className="text-xs font-medium text-white">
                  {label}
                  {requiredMark}
                </div>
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

        // 2.2) 枚举型 -> 下拉单选框（优先于普通 string/number 匹配，保留原始数值/布尔类型）
        if (prop.enum && prop.enum.length > 0) {
          return (
            <div key={key} className="space-y-1">
              <label htmlFor={fieldId} className="block text-xs font-medium text-white">
                {label}
                {requiredMark}
              </label>
              <select
                id={fieldId}
                value={String(current ?? "")}
                onChange={(e) => {
                  const matched = prop.enum?.find((opt) => String(opt) === e.target.value);
                  updateField(key, matched !== undefined ? matched : e.target.value);
                }}
                className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-2.5 py-1.5 text-xs text-white outline-none focus:border-white"
              >
                {prop.enum.map((opt) => (
                  <option key={String(opt)} value={String(opt)}>
                    {String(opt)}
                  </option>
                ))}
              </select>
              {prop.description && <p className="text-[11px] text-[#767676]">{prop.description}</p>}
            </div>
          );
        }

        // 2.3) 数值型 -> 受控数字输入（支持清空后重新输入）
        if (prop.type === "integer" || prop.type === "number") {
          return (
            <div key={key} className="space-y-1">
              <label htmlFor={fieldId} className="block text-xs font-medium text-white">
                {label}
                {requiredMark}
              </label>
              <NumericFieldInput
                id={fieldId}
                prop={prop}
                current={current}
                onCommit={(num) => updateField(key, num)}
              />
              {prop.description && <p className="text-[11px] text-[#767676]">{prop.description}</p>}
            </div>
          );
        }

        // 2.4) 数组/对象型 -> 受控 JSON 文本框，实体切换时同步并展示行内语法错误
        if (prop.type === "array" || prop.type === "object") {
          return (
            <div key={key} className="space-y-1">
              <label htmlFor={fieldId} className="block text-xs font-medium text-white">
                {label}
                {t("ui.params.json_hint")}
                {requiredMark}
              </label>
              <JsonFieldTextarea
                id={fieldId}
                value={current ?? (prop.type === "array" ? [] : {})}
                rows={3}
                errorLabel={t("ui.modal.invalid_json")}
                onCommit={(parsed) => updateField(key, parsed)}
                onErrorChange={(err) => handleFieldError(key, err)}
              />
              {prop.description && <p className="text-[11px] text-[#767676]">{prop.description}</p>}
            </div>
          );
        }

        // 2.5) 字符串及其他未特化类型 -> 通用单行文本输入框
        return (
          <div key={key} className="space-y-1">
            <label htmlFor={fieldId} className="block text-xs font-medium text-white">
              {label}
              {requiredMark}
            </label>
            <input
              id={fieldId}
              type="text"
              value={String(current ?? "")}
              onChange={(e) => updateField(key, e.target.value)}
              className="w-full rounded-[4px] border border-[#aaaaaa]/30 bg-[#141619] px-2.5 py-1.5 text-xs text-white outline-none focus:border-white"
            />
            {prop.description && <p className="text-[11px] text-[#767676]">{prop.description}</p>}
          </div>
        );
      })}
    </div>
  );
}
