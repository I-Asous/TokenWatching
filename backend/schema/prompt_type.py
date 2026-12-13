from pydantic import BaseModel

class PromptTypeInsert(BaseModel):
    user_id: str
    prompt_id: int
    prompt_type: str
