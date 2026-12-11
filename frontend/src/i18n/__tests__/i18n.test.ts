import { describe, expect, it } from "vitest";
import { enUS } from "../locales/en-US";
import { zhCN } from "../locales/zh-CN";

function extractPlaceholders(template: string): string[] {
  const matches = template.match(/\{(\w+)\}/g) ?? [];
  return [...new Set(matches)].sort();
}

describe("i18n locale parity", () => {
  it("keeps identical key sets between zh-CN and en-US", () => {
    const zhKeys = Object.keys(zhCN).sort();
    const enKeys = Object.keys(enUS).sort();
    expect(enKeys).toEqual(zhKeys);
  });

  it("keeps identical {param} placeholders for every key", () => {
    for (const key of Object.keys(zhCN) as Array<keyof typeof zhCN>) {
      const zhPlaceholders = extractPlaceholders(zhCN[key]);
      const enPlaceholders = extractPlaceholders(enUS[key]);
      expect(enPlaceholders, `Placeholder mismatch for key "${key}"`).toEqual(zhPlaceholders);
    }
  });
});
