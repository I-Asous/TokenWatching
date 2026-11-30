import { useEffect, useState } from "react";
import { useApi } from "../api";
import type { PromptActivity } from "../types";
import RemovedPromptText from "./RemovedPromptText";
import { OptimizerDetails, ValidatorDetails } from "./PromptAnalysisDetails";

type SavedValidation = {
  passed?: boolean;
  pass?: boolean;
  score: number;
  reasoning: string;
};

function SavedValidator({ optimizedId }: { optimizedId: number }) {
  const api = useApi();
  const [validations, setValidations] = useState<SavedValidation[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void api(`/validations?optimized_prompt_id=${optimizedId}`, { signal })
      .then((data: SavedValidation[] | null) => {
        if (signal.aborted) return;
        setValidations(data ?? []);
        setError("");
      })
      .catch((error: unknown) => {
        if (signal.aborted) return;
        setValidations([]);
        setError(error instanceof Error ? error.message : "Could not load saved validator findings.");
      });
    return () => controller.abort();
  }, [api, optimizedId]);

  return <ValidatorDetails validations={validations?.map(({ score, passed, pass, reasoning }) =>
    ({ score, passed: passed ?? pass, reasoning })) ?? null} error={error} />;
}

export default function HistoryPromptDetails({ item, hasRewrite }: { item: PromptActivity; hasRewrite: boolean }) {
  return <>
    {hasRewrite && <RemovedPromptText original={item.org_prompt_txt} result={item.optimized_prompt_txt ?? item.org_prompt_txt} />}
    {hasRewrite && <OptimizerDetails originalTokens={item.org_prompt_tokens} optimizedTokens={item.optimized_prompt_tokens}
      savedTokens={item.tokens_saved} savedPercent={item.percent_saved} />}
    {item.optimized_prompt_id != null && <SavedValidator key={item.optimized_prompt_id} optimizedId={item.optimized_prompt_id} />}
  </>;
}
