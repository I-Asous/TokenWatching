from supabase import Client

from schema.prompt_type import PromptTypeInsert

def create_prompt_types(db: Client, prompt_types: list[PromptTypeInsert]) -> list[dict]:
   try:
      response = db.table("prompt_type").upsert([t.model_dump(mode="json") for t in prompt_types], on_conflict="prompt_id,prompt_type", ignore_duplicates=True).execute()
      return response.data
   except Exception as e:
      raise RuntimeError(f"Database error: {str(e)}")
