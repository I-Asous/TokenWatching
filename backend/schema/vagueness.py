from datetime import datetime

from pydantic import BaseModel

class Vagueness(BaseModel):
    vagueness_id: int
    user_id: str
    run_id: int
    level: str
    score: int
    created_at: datetime

class VaguenessInsert(BaseModel):
    user_id: str
    run_id: int
    level: str
    score: int
