"""
The shared spaCy model. The Auditor and the analysis checks (intent, locks, style, vagueness) all parse with it, so
it lives below them all instead of in any one of them.
"""
import logging
from functools import lru_cache

import spacy

logger = logging.getLogger(__name__)

#en_core_web_sm is the small English model (python -m spacy download en_core_web_sm)
SPACY_MODEL = "en_core_web_sm"

"""
* @brief Loads the spaCy English model once and reuses it.
* @post
* 1. The model is loaded without the named-entity recognizer, which no check uses.
* 2. If the model isn't installed, a warning is logged (once) and None is returned,
*    so the spaCy checks are skipped instead of breaking the audit.
"""
@lru_cache(maxsize=1)
def loadNlp():
    try:
        return spacy.load(SPACY_MODEL, exclude=["ner"])
    except OSError:
        logger.warning("spaCy model %s is not installed, skipping spaCy checks. Install it with: python -m spacy download %s",
                       SPACY_MODEL, SPACY_MODEL)
        return None

#Parsed texts kept for reuse. One run parses a few texts (the prompt, its prose, the local rewrite, each draft);
#this covers many runs' worth while keeping memory bounded (a Doc for a 20,000-character prompt is a few MB)
PARSE_CACHE_SIZE = 128

"""
* @brief Parses a text with the shared model, once.
* @post
* 1. The same text gets the same Doc back without being parsed again: the Auditor, the style, vagueness, locks and
*    intent checks all read the prompt, so it was parsed 4-6 times a run.
* 2. Callers only read the Doc. Changing it (a custom extension attribute, retokenizing) would change it for every
*    caller after them.
* 3. Callers check loadNlp() for None first, as before, and only parse when the model is there.
"""
@lru_cache(maxsize=PARSE_CACHE_SIZE)
def parse(text: str):
    return loadNlp()(text)
