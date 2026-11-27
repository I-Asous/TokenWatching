import logging
from functools import partial, wraps

logger = logging.getLogger(__name__)

# decorators for Orchestrator service

# ignores any database errors that happen in the function, logs them, and increments failed_saves. 
# returns None if the run_id is None (the run hasn't been saved yet)
def ignore_db_errors(func):
    @wraps(func)
    def wrapper(self, *args, **kwargs):
        if self.run_id is None:
            return None
        try:
            return func(self, *args, **kwargs)
        except Exception:
            self.failed_saves += 1
            logger.exception("%s failed for run %s", func.__qualname__, self.run_id)
            return None
    return wrapper

# for the RunOrchestrator, allows us to keep the saves in memory and only write them when flush() is called, so the person doesn't wait on the database for it.
# basically, we made sure the class has access to the pending list and the defer_saves attribute. we add flush() to write the saves in order.
def deferred_saves(cls):
    init = cls.__init__

    @wraps(init)
    def __init__(self, *args, defer_saves=False, **kwargs):
        init(self, *args, **kwargs)
        self.defer_saves = defer_saves
        self.pending = []

    def flush(self):
        while self.pending:
            self.pending.pop(0)()

    cls.__init__ = __init__
    cls.flush = flush
    return cls

# this is for the functions in the RunOrchestrator that save things to the database. 
# if defer_saves is true, we just add the function to the pending list and don't run it yet. 
# if it's false, we run it immediately.
def defer_save(func):
    @wraps(func)
    def wrapper(self, *args, **kwargs):
        if self.defer_saves:
            self.pending.append(partial(func, self, *args, **kwargs))
        else:
            func(self, *args, **kwargs)
    return wrapper
