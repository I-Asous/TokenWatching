from datetime import datetime

from typing import Literal

from pydantic import BaseModel, Field, SecretStr, model_validator

from schema.context import ContextCreate

class Orchestration(BaseModel):
    run_id: int
    user_id: str
    prompt_id: int
    status: str
    final_optimized_prompt_id: int | None = None
    error_stage: str | None = None
    error_message: str | None = None
    reply: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    updated_at: datetime

class OrchestrationCreate(BaseModel):
    prompt_id: int

class OrchestrationUpdate(BaseModel):
    status: str
    final_optimized_prompt_id: int | None = None
    error_stage: str | None = None
    error_message: str | None = None
    finished_at: datetime | None = None

class OrchestrationInsert(OrchestrationCreate):
    user_id: str
    reply: str | None = None

MAX_PROMPT_LENGTH = 20000
# most messages in the chat about one prompt (the agent's and the person's together)
MAX_CONVERSATION_MESSAGES = 20

# one message in the chat about a prompt. "user": the person's reply (an answer, or what to change).
# "assistant": the agent's reply from an earlier result (result.reply), with the questions it asked (result.questions)
# and the rewrite it showed (result.finalPrompt). It only guides the next rewrite, it's never pasted into the prompt
class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2000)
    questions: list[str] = Field(default_factory=list, max_length=3)
    prompt: str = Field(default="", max_length=MAX_PROMPT_LENGTH)

class OrchestrationRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_LENGTH)
    target: str
    # send the same prompt again with the whole chat so far; the agent replies and rewrites with it as guidance
    conversation: list[ChatMessage] = Field(default_factory=list, max_length=MAX_CONVERSATION_MESSAGES)
    # false (default): only the free local cleanup runs and the answer comes back at once, with canOptimizeFurther
    # set when the LLM pass could do more. true: the full pass (Optimizer + Validator), e.g. from "Optimize further"
    optimizeFurther: bool = False
    # the person's input price in USD per 1,000 tokens for this target (extension Settings), so the audit's saved
    # cost is the one they're shown. None (not set) prices it from config/prices.yaml instead
    inputTokenRate: float | None = Field(default=None, ge=0)
    context: list[ContextCreate] = Field(default_factory=list, max_length=5)
    # Anthropic key
    apiKey: SecretStr | None = Field(default=None, max_length=200)
    prompt_id: int | None = None

    @model_validator(mode="after")
    def paid_pass_needs_api_key(self):
        if self.optimizeFurther and not self.apiKey:
            raise ValueError("Make it clearer needs your Anthropic API key")
        return self
