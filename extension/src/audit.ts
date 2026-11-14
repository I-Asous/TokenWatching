import type { PromptTarget } from "./promptCapture";

export type AuditRequest = {
  prompt: string;
  target: PromptTarget;
};

export type AuditResponse = {
  auditResult: {
    token_count: number;
    estimatedCost: number;
    severity: string;
    issues: string[];
  };
  promptTypes: string[];
};

type AuditApi = (path: string, init?: RequestInit) => Promise<unknown>;

export function isAuditResponse(value: unknown): value is AuditResponse {
  const data = value as Partial<AuditResponse> | null;
  const audit = data?.auditResult;
  if (!audit || !Number.isFinite(audit.token_count) || audit.token_count < 0
    || !Number.isFinite(audit.estimatedCost) || audit.estimatedCost < 0
    || typeof audit.severity !== "string" || !Array.isArray(audit.issues)
    || !audit.issues.every((issue) => typeof issue === "string")
    || !Array.isArray(data?.promptTypes) || !data.promptTypes.every((type) => typeof type === "string")) {
    return false;
  }
  return true;
}

export async function runAudit(api: AuditApi, request: AuditRequest): Promise<AuditResponse> {
  const data = await api("/orchestrator/audit", {
    method: "POST",
    body: JSON.stringify(request),
  });
  if (!isAuditResponse(data)) throw new Error("Could not read the audit response. Please try again.");
  return data;
}
