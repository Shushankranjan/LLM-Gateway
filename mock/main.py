import asyncio
import json
import time
import uuid
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

app = FastAPI()


class Control(BaseModel):
    mode: Literal["ok", "error500", "error429", "stall", "cut_stream"] = "ok"
    delay_ms: int = Field(default=0, ge=0, le=60000)


control = Control()
calls = 0


class Message(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    model: str
    messages: list[Message]
    max_tokens: int = 512
    stream: bool = False
    stream_options: dict | None = None


@app.get("/healthz")
async def health():
    return {"status": "ok"}


@app.post("/_control")
async def set_control(body: Control):
    global control, calls
    control, calls = body, 0
    return control.model_dump()


@app.get("/_control")
async def get_control():
    return {**control.model_dump(), "calls": calls}


@app.post("/v1/chat/completions")
async def chat(body: ChatRequest):
    global calls
    calls += 1
    current = control.model_copy()
    delay = current.delay_ms / 1000
    if current.mode == "stall":
        delay = max(delay, 60)
    await asyncio.sleep(delay)
    if current.mode in ("error500", "error429"):
        return JSONResponse(status_code=int(current.mode[5:]), content={"error": "Mock failure"})
    identity = f"chatcmpl-{uuid.uuid4().hex}"
    usage = {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}
    if body.stream:
        async def chunks():
            def event(delta, finish=None, usage=None):
                value = {"id": identity, "object": "chat.completion.chunk", "model": body.model,
                         "created": int(time.time()),
                         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                if usage is not None:
                    value.update(choices=[], usage=usage)
                return "data: " + json.dumps(value) + "\n\n"
            yield event({"role": "assistant", "content": "Mock "})
            await asyncio.sleep(0.01)
            if current.mode == "cut_stream":
                return  # Premature EOF: no finish event or [DONE].
            yield event({"content": "answer"})
            yield event({}, "stop")
            if body.stream_options and body.stream_options.get("include_usage"):
                yield event({}, usage=usage)
            yield "data: [DONE]\n\n"
        return StreamingResponse(chunks(), media_type="text/event-stream")
    return {
        "id": identity, "object": "chat.completion", "created": int(time.time()),
        "model": body.model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "Mock answer"},
                     "finish_reason": "stop"}], "usage": usage,
    }
