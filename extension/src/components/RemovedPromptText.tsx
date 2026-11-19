import { useMemo } from "react";
import { removedPromptParts } from "../promptDiff";

export default function RemovedPromptText({ original, result }: { original: string; result: string }) {
  const parts = useMemo(() => removedPromptParts(original, result), [original, result]);
  const hasRemovals = parts.some((part) => part.removed);
  if (!hasRemovals) return null;

  return (
    <div className="auditor-removals">
      <h4>What the auditor flagged</h4>
      <p className="auditor-original-comparison" aria-label="Original prompt with removed or replaced text crossed out">
        {parts.map((part, index) => part.removed
          ? <del className="auditor-removed-text" title="Removed or replaced in the final result" key={index}>{part.text}</del>
          : <span key={index}>{part.text}</span>)}
      </p>
    </div>
  );
}
