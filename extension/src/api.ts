import { useAuth } from '@clerk/chrome-extension';
import { useCallback, useEffect, useRef } from 'react';
import { runOrchestration, type OrchestrationRequest } from './orchestrator';
import { loadApiKey } from './settings';
import { inputTokenRate } from './pricing';
import { loadPreferences } from './settings';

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

  return useCallback(async (body: OrchestrationRequest, onStage: (stage: string) => void) => {
    const controller = new AbortController();
    controllers.current.add(controller);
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
      // Send the rate the popup prices this prompt at, so the backend saves the same cost
      const rate = inputTokenRate((await loadPreferences()).inputTokenPrices, body.target);
      return await runOrchestration(apiBaseUrl, token, { ...body, inputTokenRate: rate }, onStage, controller.signal);
    } finally {
      controllers.current.delete(controller);
    }
  }, [getToken, userId]);
}
