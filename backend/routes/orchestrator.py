import asyncio
import logging
from contextlib import suppress
from typing import Annotated

from anyio import from_thread, to_thread
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError

from agents.pipeline.results import OrchestrationResult
from agents.rewrite.optimizer import ChatMessage
from auth import ALLOWED_ORIGINS, current_user, verify_token
from schema.orchestration import OrchestrationRequest
from service.orchestrator import RunOrchestrator

logger = logging.getLogger(__name__)

router = APIRouter()
# websockets can't use the router's token header check, so this one checks the token itself
ws_router = APIRouter()

# how long a new connection gets to send its token and prompt
FIRST_MESSAGE_TIMEOUT = 10

# the chat about the prompt, in the form the pipeline takes
def to_conversation(body: OrchestrationRequest) -> list[ChatMessage]:
    return [ChatMessage(role=item.role, content=item.content, questions=list(item.questions), prompt=item.prompt)
            for item in body.conversation]

# Anthropic key
def api_key(body: OrchestrationRequest) -> str | None:
    return body.apiKey.get_secret_value() if body.apiKey else None

# this is a route that should be able to call the orchestrator of the
# ai agents and be able to return the final result of the orchestrator,
# and any messages in between!
@router.post("", response_model=OrchestrationResult)
def orchestrator(body: OrchestrationRequest, user_id: Annotated[str, Depends(current_user)],
                 background_tasks: BackgroundTasks):
    # the run's history is written after the response is sent (RunOrchestrator.defer_saves)
    run = RunOrchestrator(user_id=user_id, prompt=body.prompt, target=body.target, context=body.context,
                          conversation=to_conversation(body), llm=body.optimizeFurther, api_key=api_key(body),
                          prompt_id=body.prompt_id, model=body.model, defer_saves=True)
    try:
        result = run.execute()
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=f"orchestrator: {e}") from e
    background_tasks.add_task(run.flush)
    return result


# same as the route above, but sends {"stage": ...} each time the pipeline moves on, {"stage": "draft", "result": ...}
# with the free result while the LLM pass runs (when there is one), then {"stage": "done", "result": ...} or
# {"stage": "failed"}, and {"stage": "saved"} once the run's history is written, so the extension reloads its
# History after that and sees this run
@ws_router.websocket("/ws")
async def orchestrator_ws(websocket: WebSocket):
    # CORS
    if websocket.headers.get("origin") not in ALLOWED_ORIGINS:
        await websocket.close(code=1008)
        return
    await websocket.accept()

    try:
        message = await asyncio.wait_for(websocket.receive_json(), FIRST_MESSAGE_TIMEOUT)
        body = OrchestrationRequest.model_validate(message)
        user_id = verify_token(message.get("token", ""))
    except (TimeoutError, ValueError, ValidationError, HTTPException):
        await websocket.close(code=1008)
        return
    except WebSocketDisconnect:
        return

    # hands each stage back
    def send_stage(stage: str):
        from_thread.run(websocket.send_json, {"stage": stage})

    # hands the free result back while the LLM pass runs
    def send_draft(result: OrchestrationResult):
        from_thread.run(websocket.send_json, {"stage": "draft", "result": jsonable_encoder(result)})

    run = RunOrchestrator(user_id=user_id, prompt=body.prompt, target=body.target,
                          context=body.context, conversation=to_conversation(body), llm=body.optimizeFurther,
                          api_key=api_key(body), prompt_id=body.prompt_id, model=body.model, on_stage=send_stage,
                          on_draft=send_draft, defer_saves=True)
    try:
        result = await to_thread.run_sync(run.execute)
        reply = {"stage": "done", "result": {**jsonable_encoder(result), "prompt_id": run.prompt_id,
                                                   "redactions": run.redactor.toValue}}
    except Exception:
        logger.exception("orchestrator websocket run failed")
        reply = {"stage": "failed"}

    # the person gets the result first; the run's history is written after it (a failed run saved its own)
    with suppress(RuntimeError, WebSocketDisconnect):
        await websocket.send_json(reply)
    await to_thread.run_sync(run.flush)
    with suppress(RuntimeError, WebSocketDisconnect):
        await websocket.send_json({"stage": "saved"})
        await websocket.close()
