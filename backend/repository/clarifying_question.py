from datetime import datetime, timezone

from supabase import Client

from schema.clarifying_question import ClarifyingQuestionInsert

def get_run_questions(db: Client, run_ids: list[int]) -> list[dict]:
   try:
      response = db.table("clarifying_question").select("*").in_("run_id", run_ids).execute()
      return response.data
   except Exception as e:
      raise RuntimeError(f"Database error: {str(e)}")

def create_questions(db: Client, questions: list[ClarifyingQuestionInsert]) -> list[dict]:
   try:
      response = db.table("clarifying_question").insert([q.model_dump(mode="json") for q in questions]).execute()
      return response.data
   except Exception as e:
      raise RuntimeError(f"Database error: {str(e)}")

def answer_question(db: Client, question_id: int, answer: str) -> list[dict]:
   try:
      response = db.table("clarifying_question").update({"answer": answer, "answered_at": datetime.now(timezone.utc).isoformat()}).eq("question_id", question_id).execute()
      return response.data
   except Exception as e:
      raise RuntimeError(f"Database error: {str(e)}")
