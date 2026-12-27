"""A stand-in for Bedrock's ConverseStream API, for tests without an AWS account.

It is not a model. It follows a short script so that the agent makes real tool
calls, and it rejects any request that does not carry the real API key, which
proves that the egress gateway added it.
"""

import asyncio
import json
import os
import struct
from binascii import crc32

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

app = FastAPI()
EXPECTED = "Bearer " + os.environ["EXPECTED_KEY"]
seen = {"accepted": 0, "rejected": 0}


def frame(event: str, payload: dict) -> bytes:
    """Encode one AWS event stream message."""
    headers = b""
    for name, value in (
        (":event-type", event),
        (":content-type", "application/json"),
        (":message-type", "event"),
    ):
        headers += struct.pack("!B", len(name)) + name.encode()
        headers += struct.pack("!BH", 7, len(value)) + value.encode()
    body = json.dumps(payload).encode()
    prelude = struct.pack("!II", 16 + len(headers) + len(body), len(headers))
    message = prelude + struct.pack("!I", crc32(prelude)) + headers + body
    return message + struct.pack("!I", crc32(message))


def text_reply(text: str) -> list[bytes]:
    return [
        frame("messageStart", {"role": "assistant"}),
        frame("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": text}}),
        frame("contentBlockStop", {"contentBlockIndex": 0}),
        frame("messageStop", {"stopReason": "end_turn"}),
    ]


def tool_calls(n: int, calls: list[tuple[str, dict]]) -> list[bytes]:
    frames = [frame("messageStart", {"role": "assistant"})]
    for i, (name, args) in enumerate(calls):
        start = {"toolUse": {"toolUseId": f"tool-{n}-{i}", "name": name}}
        delta = {"toolUse": {"input": json.dumps(args)}}
        frames += [
            frame("contentBlockStart", {"contentBlockIndex": i, "start": start}),
            frame("contentBlockDelta", {"contentBlockIndex": i, "delta": delta}),
            frame("contentBlockStop", {"contentBlockIndex": i}),
        ]
    return frames + [frame("messageStop", {"stopReason": "tool_use"})]


def next_step(messages: list[dict]) -> list[bytes]:
    n = len(messages)
    if any("toolResult" in block for block in messages[-1]["content"]):
        results = json.dumps(messages[-1]["content"])
        if "refunded" in results:
            return text_reply("Good news: your refund has been issued.")
        return text_reply("I have sent your refund to a supervisor for approval.")
    said = " ".join(b.get("text", "") for b in messages[-1]["content"])
    if "supervisor approved" in said:
        return tool_calls(n, [("issue_refund", {"order_id": "NW-1042"})])
    if "NW-1042" in said:
        return tool_calls(
            n,
            [
                ("look_up_order", {"order_id": "NW-1042"}),
                ("save_note", {"note": "Tent NW-1042 arrived with a broken pole."}),
                ("request_refund", {"order_id": "NW-1042", "reason": "broken pole"}),
            ],
        )
    return text_reply(f"I still have all {n} messages of this case in memory.")


@app.post("/model/{model_id:path}/converse-stream")
async def converse_stream(model_id: str, request: Request) -> Response:
    if request.headers.get("authorization") != EXPECTED:
        seen["rejected"] += 1
        return JSONResponse({"message": "bad API key"}, 403)
    seen["accepted"] += 1
    body = await request.json()
    await asyncio.sleep(float(os.environ.get("THINK_SECONDS", "0.5")))
    frames = next_step(body["messages"])
    usage = {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}
    frames.append(frame("metadata", {"usage": usage, "metrics": {"latencyMs": 1}}))
    return Response(b"".join(frames), media_type="application/vnd.amazon.eventstream")


@app.get("/seen")
async def get_seen() -> dict:
    return seen
