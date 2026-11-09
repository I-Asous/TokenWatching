import type { UserPreferences } from "./settings";

export function inputTokenCost(tokens: number | null | undefined, rate: number | null): number | null {
  if (tokens == null || !Number.isFinite(tokens) || tokens < 0
    || rate === null || !Number.isFinite(rate) || rate < 0) return null;
  const cost = tokens * rate / 1000;
  return Number.isFinite(cost) ? cost : null;
}

export function inputTokenRate(prices: UserPreferences["inputTokenPrices"], target: string): number | null {
  return target === "chatgpt" || target === "claude" ? prices[target] : null;
}

export function formatUsd(value: number): string {
  if (value > 0 && value < 0.000001) return "<$0.000001";
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 6 }).format(value);
}
