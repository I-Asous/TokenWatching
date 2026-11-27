from supabase import Client

from repository.storage import delete_context_file, context_file_exists
from repository.context import update_context
from schema.context import ContextCreate, ContextUpdate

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

# we use this in the orchestrator to check that the context is valid before we send it to the db
# we make sure that it is legit context and not fake!
# TODO: change the exception bc it's generic right now
def checkContext(db: Client, user_id: str, context: list[ContextCreate]):
    for i in context:
        # checking to make sure that the file is actually the user's file
        curr = i.file_link
        folder = curr.split("/")

        # since files should be in the "user_id/id.ext" format
        if len(folder) != 2:
            raise Exception("this is not a valid file link")

        # check to make sure the file is theirs
        # we check [-2] in the case that people upload a file like "attacker/../victim/whatever.ext"
        # in this case the .. collapses and supabase gets "victim/whatever.ext" that is bad security!!
        if folder[-2] != user_id:
            raise Exception("this is not your file")

        # checking to make sure the file actually exists
        if not context_file_exists(db=db,path=curr):
            raise Exception("this file doesn't even exist!")