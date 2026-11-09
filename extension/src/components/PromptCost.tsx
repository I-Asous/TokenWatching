import { usePreferences } from "../hooks/usePreferences";
import { formatUsd, inputTokenCost, inputTokenRate } from "../pricing";

type PromptCostProps = {
  target: string;
  originalTokens: number | null | undefined;
  optimizedTokens?: number | null | undefined;
  tokensSaved: number | null | undefined;
};

export default function PromptCost({ target, originalTokens, optimizedTokens, tokensSaved }: PromptCostProps) {
  const preferences = usePreferences();
  if (!preferences) return null;
  const rate = inputTokenRate(preferences.inputTokenPrices, target);
  const before = inputTokenCost(originalTokens, rate);
  const saved = inputTokenCost(tokensSaved, rate);
  const remaining = optimizedTokens ?? (originalTokens != null && tokensSaved != null
    ? Math.max(0, originalTokens - tokensSaved) : null);
  const after = inputTokenCost(remaining, rate);
  if (before === null && saved === null && after === null) return null;
  return <div className="prompt-cost">
    <strong>Estimated input cost</strong>
    {before !== null && after !== null && <p>{formatUsd(before)} → {formatUsd(after)}</p>}
    {saved !== null && <p className="prompt-cost-saved">{formatUsd(saved)} saved</p>}
    <small>Your rate: {formatUsd(rate!)} / 1,000 tokens · {target === "claude" ? "Claude" : "ChatGPT"}</small>
  </div>;
}
