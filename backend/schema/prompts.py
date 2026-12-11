from datetime import datetime

from pydantic import BaseModel, Field

class Prompt(BaseModel):
    prompt_id: int
    user_id: str
    txt_prompt: str
    target: str | None
    inputted_at: datetime

class PromptCreate(BaseModel):
    txt_prompt: str = Field(min_length=1)
    target: str | None = None

class PromptInsert(PromptCreate):
    user_id: str

