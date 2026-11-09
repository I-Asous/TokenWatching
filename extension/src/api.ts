import { useAuth } from '@clerk/chrome-extension';
import { useCallback, useEffect, useRef } from 'react';
import { runOrchestration, type OrchestrationRequest } from './orchestrator';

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
  const { getToken } = useAuth();
  const controllers = useRef(new Set<AbortController>());

  useEffect(() => () => {
    for (const controller of controllers.current) controller.abort();
    controllers.current.clear();
  }, []);

  return useCallback(async (body: OrchestrationRequest, onStage: (stage: string) => void) => {
    const controller = new AbortController();
    controllers.current.add(controller);
    try {
      const token = await getToken();
      if (!token) throw new Error('Sign in to optimize prompts.');
      const apiBaseUrl = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
      return await runOrchestration(apiBaseUrl, token, body, onStage, controller.signal);
    } finally {
      controllers.current.delete(controller);
    }
  }, [getToken]);
}
