import { useEffect, useState } from "react";

export interface ClearableNumberInputProps {
  id?: string;
  value: number;
  fallbackValue: number;
  min?: number;
  max?: number;
  step?: number;
  className?: string;
  "aria-label"?: string;
  onChangeValue: (next: number) => void;
}

/**
 * 可清空的数字输入框：允许用户使用 Backspace 清空或输入小数中间态，仅在有效数值时同步草稿，失焦时兜底回填默认值。
 */
export function ClearableNumberInput({
  id,
  value,
  fallbackValue,
  min,
  max,
  step,
  className,
  "aria-label": ariaLabel,
  onChangeValue,
}: ClearableNumberInputProps) {
  const [text, setText] = useState<string>(String(value));
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (!focused) {
      setText(String(value));
    }
  }, [value, focused]);

  return (
    <input
      id={id}
      type="number"
      min={min}
      max={max}
      step={step}
      aria-label={ariaLabel}
      value={text}
      onFocus={() => setFocused(true)}
      onChange={(e) => {
        const raw = e.target.value;
        setText(raw);
        if (raw.trim() === "") return;
        const parsed = Number(raw);
        if (Number.isFinite(parsed)) {
          onChangeValue(min !== undefined ? Math.max(min, parsed) : parsed);
        }
      }}
      onBlur={() => {
        setFocused(false);
        const trimmed = text.trim();
        const parsed = Number(trimmed);
        if (trimmed === "" || !Number.isFinite(parsed)) {
          setText(String(fallbackValue));
          onChangeValue(fallbackValue);
          return;
        }
        const normalized = min !== undefined ? Math.max(min, parsed) : parsed;
        setText(String(normalized));
        onChangeValue(normalized);
      }}
      className={className}
    />
  );
}
