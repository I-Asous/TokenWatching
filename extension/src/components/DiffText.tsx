import { useMemo } from "react";
import { removedPromptParts } from "../promptDiff";

// The result with what was cut shown inverted, like selected text, and each removal marked with a minus sign so
// the change reads without relying on color
export default function DiffText({ original, result }: { original: string; result: string }) {
  const parts = useMemo(() => removedPromptParts(original, result), [original, result]);
  return <p className="diff" aria-label="Original prompt with removed text marked">
    {parts.map((part, index) => part.removed
      ? <span className="del" key={index} title="removed">−&#8239;{part.text}</span>
      : <span key={index}>{part.text}</span>)}
  </p>;
}
