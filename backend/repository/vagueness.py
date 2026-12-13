from supabase import Client

from schema.vagueness import VaguenessInsert

def create_vagueness(db: Client, vagueness: VaguenessInsert) -> list[dict]:
   try:
      response = db.table("vagueness").insert(vagueness.model_dump(mode="json")).execute()
      return response.data
   except Exception as e:
      raise RuntimeError(f"Database error: {str(e)}")
