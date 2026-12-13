
from datetime import datetime

from fastapi import APIRouter, HTTPException

from auth import UserDB

router = APIRouter()

@router.get("/stats")
def get_stats(db: UserDB, timeframe: str, start: datetime | None = None, end: datetime | None = None): # import user db to just get the users stuff...
    try:
        return db.rpc("get_user_stats", {
            "timeframe": timeframe,
            "period_start": start.isoformat() if start else None,
            "period_end": end.isoformat() if end else None,
        }).execute().data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")




