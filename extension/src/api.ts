import { useAuth } from '@clerk/chrome-extension';
import { useCallback, useEffect, useRef } from 'react';
import { runOrchestration, type OrchestrationRequest, type OrchestrationResponse } from './orchestrator';
import { loadApiKey } from './settings';
import { markCleanPrompt } from './cleanHistory';

export function useApi() {
  const { getToken } = useAuth();

  return useCallback(async (path: string, init: RequestInit = {}) => {
    const token = await getToken();
    const apiBaseUrl = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
    const res = await fetch(`${apiBaseUrl}${path}`, {
      ...init,
      headers: { ...init.headers, 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => null) as { detail?: string } | null;
      throw new Error(body?.detail || `${res.status} ${res.statusText}`);
    }
    return res.json();
  }, [getToken]);
}

export function useOrchestrator() {
  const { getToken, userId } = useAuth();
  const controllers = useRef(new Set<AbortController>());

  useEffect(() => () => {
    for (const controller of controllers.current) controller.abort();
    controllers.current.clear();
  }, [userId]);

  // onDraft gets the free result while the AI rewrite is still running. History reloads again once the backend has
  // saved the run (it writes the run's history after sending the result)
  // cancel: aborting it stops this run (Esc while "Make it clearer" runs); the free result already shown is kept
  return useCallback(async (body: OrchestrationRequest, onStage: (stage: string) => void,
    onDraft?: (draft: OrchestrationResponse) => void, cancel?: AbortSignal) => {
    const controller = new AbortController();
    controllers.current.add(controller);
    const abort = () => controller.abort();
    cancel?.addEventListener('abort', abort, { once: true });
    if (cancel?.aborted) controller.abort();
    try {
      const token = await getToken();
      if (!token) throw new Error('Sign in to optimize prompts.');
      const request = { ...body };
      if (body.optimizeFurther) {
        const apiKey = (await loadApiKey()).trim();
        if (!apiKey) throw new Error('Add your Anthropic API key in Settings to optimize prompts.');
        request.apiKey = apiKey;
      } else {
        delete request.apiKey;
      }
      const apiBaseUrl = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
      const result = await runOrchestration(apiBaseUrl, token, request, onStage, controller.signal, {
        ...(onDraft ? { onDraft } : {}),
        onSaved: () => { window.dispatchEvent(new Event('prompt-history-updated')); },
      });
      if (!request.optimizeFurther && !result.error) {
        await markCleanPrompt(userId, result.prompt_id).catch(() => {});
      }
      return result;
    } finally {
      cancel?.removeEventListener('abort', abort);
      controllers.current.delete(controller);
    }
  }, [getToken, userId]);
}
