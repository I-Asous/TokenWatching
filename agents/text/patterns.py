"""
Regexes for the parts of a prompt that are protected from rewriting: code blocks, URLs and quoted text. Shared by
the Auditor, the analysis checks and the rewriters, so each check agrees on what counts as code or a quote.
"""
import re

CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
URL_RE = re.compile(r"https?://[^\s)>\]]+")
#Quoted text, in double or curly quotes, or in single quotes that aren't apostrophes ("the users' table")
QUOTE_RE = re.compile(r"[\"“][^\"”]+?[\"”]|(?<!\w)'[^'\n]+?'(?!\w)")
