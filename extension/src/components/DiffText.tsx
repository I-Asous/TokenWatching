import { useMemo } from "react";
import { removedPromptParts } from "../promptDiff";

export default function DiffText({ original, result, as: Element = "p", showRemoved = true }: {
  original: string;
  result: string;
  as?: "p" | "span";
  showRemoved?: boolean;
}) {
  const parts = useMemo(() => removedPromptParts(original, result), [original, result]);
  return <Element className="diff" aria-label={showRemoved ? "Original prompt with removed text marked" : undefined}>
    {parts.map((part, index) => {
      const marked = showRemoved && part.removed;
      return <span className={marked ? "del" : undefined} key={index} title={marked ? "Removed" : undefined}>
        {marked && Element === "p" && <>−&#8239;</>}{part.text}
      </span>;
    })}
  </Element>;
}
