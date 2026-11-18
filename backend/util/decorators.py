import logging
from functools import wraps

logger = logging.getLogger(__name__)

def ignore_db_errors(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception:
            logger.exception("%s failed", func.__qualname__)
    return wrapper
