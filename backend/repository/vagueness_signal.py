from supabase import Client

from schema.vagueness_signal import VaguenessSignalInsert

def create_vagueness_signals(db: Client, signals: list[VaguenessSignalInsert]) -> list[dict]:
   try:
      response = db.table("vagueness_signal").insert([s.model_dump(mode="json") for s in signals]).execute()
      return response.data
   except Exception as e:
      raise RuntimeError(f"Database error: {str(e)}")
