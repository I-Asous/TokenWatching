import logging
from functools import wraps

logger = logging.getLogger(__name__)

def ignore_db_errors(func):
    @wraps(func)
    def wrapper(self, *args, **kwargs):
        if getattr(self, "db_error", False):
            return
        try:
            return func(self, *args, **kwargs)
        except Exception:
            logger.exception("%s failed", func.__qualname__)
            self.db_error = True
    return wrapper
