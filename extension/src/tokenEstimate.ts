// A quick local token estimate for the live meter and the in-page chip, shown as "≈". There's no free count
// endpoint to call on every keystroke, so this uses the usual ~4 characters per token for English prose. The exact
// count (the target model's own tokenizer) comes back with every Clean or Make clearer result
export function estimateTokens(text: string): number {
  const trimmed = text.trim();
  if (!trimmed) return 0;
  return Math.max(1, Math.round(trimmed.length / 4));
}

export function formatTokens(value: number): string {
  return value.toLocaleString("en-US");
}
