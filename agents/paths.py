"""
Repo locations the agents read and write. Paths are built here, once, from this file's position, so moving a module
between packages can't silently break a `Path(__file__).parent.parent` somewhere.
"""
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#Committed settings: prices.yaml, and lessons.jsonl (which the daily Overseer workflow appends to)
CONFIG_DIR = REPO_ROOT / "config"
EVALS_DIR = REPO_ROOT / "evals"
