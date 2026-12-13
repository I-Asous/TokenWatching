# checks each result run.ts sends (one JSON object per line) against the backend's OrchestrationResult
# and prints one line back for each: null when it's valid, otherwise the error

import json
import sys
from pathlib import Path

# python only looks for imports next to this file (tests/e2e/), but agents/ is at the repo root, two folders up.
# this adds the repo root so the import below works however the script is run
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pydantic import TypeAdapter

from agents.pipeline.results import OrchestrationResult

# OrchestrationResult is a plain dataclass, not a pydantic model, so TypeAdapter is what lets pydantic validate it.
# it checks every field and the nested ones (auditResult, attempts, vagueness...); extra keys like prompt_id are ignored
adapter = TypeAdapter(OrchestrationResult)
# one result per line in, one line out in the same order, so run.ts can match each answer to its result
for line in sys.stdin:
    try:
        adapter.validate_python(json.loads(line))
        print(json.dumps(None))
    # any problem (a missing field, a wrong type, bad JSON) is sent back as text instead of stopping the script
    except Exception as error:
        print(json.dumps(str(error)))
