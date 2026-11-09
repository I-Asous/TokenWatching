export type PromptPart = { text: string; removed: boolean };

const tokenize = (text: string) => text.match(/\s+|[\p{L}\p{N}_]+|[^\s\p{L}\p{N}_]/gu) ?? [];

// Find matching words in order using linear memory, including for long prompts.
function matchingIndices(original: string[], result: string[]): Set<number> {
  const kept = new Set<number>();

  function lengths(start: number, end: number, from: number, to: number, reverse: boolean) {
    const row = new Uint32Array(to - from + 1);
    for (let i = 0; i < end - start; i++) {
      let diagonal = 0;
      const word = original[reverse ? end - i - 1 : start + i];
      for (let j = 1; j <= to - from; j++) {
        const previous = row[j]!;
        row[j] = word === result[reverse ? to - j : from + j - 1]
          ? diagonal + 1 : Math.max(row[j]!, row[j - 1]!);
        diagonal = previous;
      }
    }
    return row;
  }

  function compare(start: number, end: number, from: number, to: number) {
    while (start < end && from < to && original[start] === result[from]) {
      kept.add(start++);
      from++;
    }
    while (start < end && from < to && original[end - 1] === result[to - 1]) {
      kept.add(--end);
      to--;
    }
    if (start === end || from === to) return;
    if (end - start === 1) {
      if (result.slice(from, to).includes(original[start]!)) kept.add(start);
      return;
    }
    const middle = Math.floor((start + end) / 2);
    const left = lengths(start, middle, from, to, false);
    const right = lengths(middle, end, from, to, true);
    let split = 0;
    let best = -1;
    for (let j = 0; j <= to - from; j++) {
      const score = left[j]! + right[to - from - j]!;
      if (score > best) {
        best = score;
        split = j;
      }
    }
    compare(start, middle, from, from + split);
    compare(middle, end, from + split, to);
  }

  compare(0, original.length, 0, result.length);
  return kept;
}

export function removedPromptParts(original: string, result: string): PromptPart[] {
  const tokens = tokenize(original);
  const words = tokens.filter((token) => !/^\s+$/.test(token));
  const kept = matchingIndices(words, tokenize(result).filter((token) => !/^\s+$/.test(token)));
  const parts: PromptPart[] = [];
  let wordIndex = 0;
  for (const text of tokens) {
    const removed = /^\s+$/.test(text) ? false : !kept.has(wordIndex++);
    const previous = parts.at(-1);
    if (previous?.removed === removed) previous.text += text;
    else parts.push({ text, removed });
  }
  return parts;
}
