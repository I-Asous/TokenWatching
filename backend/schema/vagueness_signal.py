from pydantic import BaseModel

class VaguenessSignal(BaseModel):
    signal_id: int
    user_id: str
    vagueness_id: int
    kind: str
    phrase: str
    points: int
    question: str

class VaguenessSignalInsert(BaseModel):
    user_id: str
    vagueness_id: int
    kind: str
    phrase: str
    points: int
    question: str = ""
