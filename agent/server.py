"""HTTP front for the case agent. This is the actor's main process."""

import asyncio
import signal
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from case_agent import Case

app = FastAPI(title="case-agent")
case = Case()
turn_lock = asyncio.Lock()
draining = False


class Message(BaseModel):
    text: str


def actor_name() -> str:
    """Read the name from the SystemInfo volume. Environment variables are
    frozen in the snapshot, so they are the same for every actor."""
    path = Path("/run/ate/actor-name")
    return path.read_text() if path.exists() else "local"


def state() -> dict:
    return {"actor": actor_name(), "draining": draining, **case.state()}


@app.get("/readyz")
async def readyz() -> dict:
    return {"ok": True}


@app.get("/state")
async def get_state() -> dict:
    return state()


@app.post("/messages")
async def post_message(message: Message) -> dict:
    async with turn_lock:
        reply = await case.run_turn(message.text)
    return {"reply": reply, "state": state()}


@app.post("/approval")
async def approve() -> dict:
    async with turn_lock:
        if not case.approve_refund():
            raise HTTPException(409, "no refund is waiting for approval")
        reply = await case.run_turn(
            "The supervisor approved the refund. Issue it now and tell the customer."
        )
    return {"reply": reply, "state": state()}


def on_sigterm(*_) -> None:
    """The worker is going away. An actor that exits cannot be suspended, so
    keep running and let the desk suspend us at the end of the turn."""
    global draining
    draining = True


class Server(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        signal.signal(signal.SIGTERM, on_sigterm)
        yield


if __name__ == "__main__":
    Server(uvicorn.Config(app, host="0.0.0.0", port=80, log_level="info")).run()
