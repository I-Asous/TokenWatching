from datetime import datetime

from pydantic import BaseModel

class ClarifyingQuestion(BaseModel):
    question_id: int
    user_id: str
    run_id: int
    question: str
    answer: str | None = None
    asked_at: datetime
    answered_at: datetime | None = None

class ClarifyingQuestionInsert(BaseModel):
    user_id: str
    run_id: int
    question: str
