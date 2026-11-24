-- Cache token counts per LLM call (agents/llm/calls.py LLMCall.cacheReadTokens / cacheWriteTokens).
-- Both are part of input_tokens. They let per-user cache reads be weighed against writes before a cache TTL
-- (calls.promptCacheTtl) is changed.
--
-- Run this BEFORE deploying the backend that writes these columns: until then every llm_call insert would fail
-- (the run still finishes, but trySave logs and drops the row).
alter table public.llm_call
  add column if not exists cache_read_tokens integer not null default 0 check (cache_read_tokens >= 0),
  add column if not exists cache_write_tokens integer not null default 0 check (cache_write_tokens >= 0);
