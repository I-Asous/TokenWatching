"""Run the existing Auditor without rewriting or persisting a prompt."""

import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.analysis.prompt_types import combineProfiles, detectPromptTypes
from agents.audit.auditor import AuditResult, auditPrompt
from auth import current_user

logger = logging.getLogger(__name__)
router = APIRouter()


class AuditOnlyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=20_000)
    target: Literal["chatgpt", "claude"]

    @field_validator("prompt")
    @classmethod
    def require_prompt_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter a prompt first.")
        return value


class AuditOnlyResponse(BaseModel):
    auditResult: AuditResult
    promptTypes: list[str]


@router.post("/audit", response_model=AuditOnlyResponse, dependencies=[Depends(current_user)])
def audit_only(body: AuditOnlyRequest):
    try:
        prompt_types = detectPromptTypes(body.prompt)
        profile = combineProfiles(prompt_types)
        return AuditOnlyResponse(
            auditResult=auditPrompt(body.prompt, body.target, skipChecks=profile.skipChecks),
            promptTypes=prompt_types,
        )
    except Exception as exc:
        logger.exception("audit-only run failed")
        raise HTTPException(status_code=500, detail="Could not audit the prompt.") from exc
