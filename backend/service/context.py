from supabase import Client

from repository.storage import delete_context_file, context_file_exists
from repository.context import update_context
from schema.context import ContextUpdate

# this is a service file to check if a file exists and then deletes (and updates db to show that the context is not in the bucket)!
def deleteContextFile(db: Client, path: str) -> dict:
    try:
        if context_file_exists(db, path):

            res = delete_context_file(db, path)
            # updates the context to say that the file is no longer in the storage 
            if context_file_exists(db, path): 
                raise RuntimeError(f"oops! we couldn't delete your file!")
            
            update_context(db, ContextUpdate(file_link=path, in_context_storage=False))
            return res

        else:
            raise FileNotFoundError(f"File {path} does not exist in the context bucket!")

    except Exception as e:
        # check if theres a better way to do this...
        raise RuntimeError(f"Service error: {str(e)}")