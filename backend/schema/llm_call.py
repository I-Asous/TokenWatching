from datetime import datetime

from pydantic import BaseModel, Field


class LlmCall(BaseModel):
    call_id: int
    user_id: str
    run_id: int
    agent: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    # of input_tokens: read from the prompt cache, and written to it (5-minute and 1-hour writes together)
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost: float | None = None
    latency_ms: int | None = None
    succeeded: bool
    error_message: str | None = None
    created_at: datetime

class LlmCallCreate(BaseModel):
    run_id: int
    agent: str
    model: str
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    # of input_tokens: read from the prompt cache, and written to it. kept so per-user reads can be weighed against
    # writes before changing a cache TTL (agents/llm/calls.py, promptCacheTtl)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    cost: float | None = Field(default=None, ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    succeeded: bool
    error_message: str | None = None

class LlmCallInsert(LlmCallCreate):
    user_id: str
