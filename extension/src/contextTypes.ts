import type { useApi } from './api';

// make sure api is called when rendering...
export type Api = ReturnType<typeof useApi>;

// the same limits the backend checks: MAX_CONTEXT_BYTES in backend/routes/context.py and
// UploadUrlsRequest.files max_length in backend/schema/context.py. checked here too so a bad file never makes a request
export const MAX_CONTEXT_BYTES = 10 * 1024 * 1024;
export const MAX_CONTEXT_FILES = 10;

// response after confirming soemthing can be uploaded
export type UploadUrlResponse = {
  filename: string;
  path: string | null;
  signed_url: string | null;
  error: string | null;
};

// to be sent to backend table
export type ContextCreate = {
  type: 'file';
  file_link: string;
  metadata?: Record<string, unknown>;
};

// the context is either created... or it is rejected
export type UploadOutcome =
  | { context: ContextCreate[] }
  | { rejected: { index: number; error: string }[] };
