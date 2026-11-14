import type { OrchestrationRequest, OrchestrationResponse } from "./orchestrator";
import type { PromptActivity } from "./types";

type RunOrchestrator = (request: OrchestrationRequest, onStage: (stage: string) => void) => Promise<OrchestrationResponse>;

export function rerunHistoryPrompt(
  item: Pick<PromptActivity, "org_prompt_txt" | "target">,
  run: RunOrchestrator,
  onStage: (stage: string) => void,
): Promise<OrchestrationResponse> {
  return run({ prompt: item.org_prompt_txt, target: item.target || "chatgpt", optimizeFurther: true }, onStage);
}
