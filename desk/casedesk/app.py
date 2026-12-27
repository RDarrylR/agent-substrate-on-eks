"""The case desk: wakes a case's agent, gives it one turn, puts it back to sleep.

Agent Substrate runs, snapshots and restores actors, but it does not decide when
an actor should sleep. That is this service's job.
"""

import asyncio
import logging
import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager

import ateapi_pb2 as pb
import grpc
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .config import Settings
from .substrate import NoWorkerFree, Substrate, wait_for_worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("casedesk")

settings = Settings()
substrate = Substrate(settings.atespace, resume_timeout=settings.startup_timeout_seconds + 60)
# One turn at a time per case. These locks live in memory, so run one replica.
locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
last_turn: dict[str, dict] = {}
ready = False


class NewCase(BaseModel):
    text: str


class Message(BaseModel):
    text: str


def state_name(actor: pb.Actor) -> str:
    return pb.ActorState.Name(actor.status.state).removeprefix("ACTOR_STATE_").lower()


def is_case(actor: pb.Actor) -> bool:
    """The atespace also holds the template's own golden actor. Skip it."""
    return actor.metadata.name.startswith("case-")


async def setup() -> None:
    global ready
    while not ready:
        try:
            await substrate.ensure_atespace()
            await substrate.ensure_template(settings.template_name, settings.template_spec())
            # If an earlier desk died in the middle of a turn, its actor is still awake.
            for actor in await substrate.list_actors():
                if is_case(actor) and actor.status.state == pb.ACTOR_STATE_RUNNING:
                    log.info("suspending %s, left running", actor.metadata.name)
                    await substrate.suspend(actor.metadata.name)
            ready = True
            log.info("ready, template %s", settings.template_name)
        except Exception as e:
            log.warning("setup failed, trying again in 5s: %s", describe(e))
            await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(setup())
    yield
    task.cancel()


app = FastAPI(title="case-desk", lifespan=lifespan)


def describe(e: Exception) -> str:
    if isinstance(e, grpc.aio.AioRpcError):
        return f"{e.code().name}: {e.details()}"
    return f"{type(e).__name__}: {e}"


@app.exception_handler(grpc.aio.AioRpcError)
async def on_grpc_error(_: Request, e: grpc.aio.AioRpcError) -> JSONResponse:
    status = 404 if e.code() == grpc.StatusCode.NOT_FOUND else 502
    return JSONResponse({"detail": describe(e)}, status)


async def run_awake(name: str, method: str, path: str, body: dict | None = None) -> dict:
    """Wake the actor, send it one request, and always put it back to sleep."""
    async with locks[name]:
        actor = await substrate.get_actor(name)
        if actor.status.state == pb.ACTOR_STATE_CRASHED:
            log.warning("%s crashed, reverting it to its last snapshot", name)
            await substrate.revert(name)

        started = time.perf_counter()
        attempt_started = started

        async def resume() -> None:
            nonlocal attempt_started
            attempt_started = time.perf_counter()
            await substrate.resume(name)

        try:
            await wait_for_worker(resume, settings.worker_wait_seconds)
        except NoWorkerFree:
            raise HTTPException(503, "no worker became free in time") from None
        except grpc.aio.AioRpcError:
            # A wake that failed here can still finish later. Do not leave it awake.
            await suspend_with_retry(name)
            raise
        awake = time.perf_counter()
        assignment = (await substrate.get_actor(name)).status.worker_assignment
        turn_started = time.perf_counter()
        try:
            result = await substrate.request(name, method, path, body)
        except httpx.HTTPStatusError as e:
            status = 409 if e.response.status_code == 409 else 502
            raise HTTPException(status, f"agent: {e.response.text[:500]}") from e
        except httpx.HTTPError as e:
            raise HTTPException(502, f"agent: {describe(e)}") from e
        finally:
            answered = time.perf_counter()
            await suspend_with_retry(name)
        asleep = time.perf_counter()

        timings = {
            "queued_ms": round((attempt_started - started) * 1000),
            "wake_ms": round((awake - attempt_started) * 1000),
            "turn_ms": round((answered - turn_started) * 1000),
            "sleep_ms": round((asleep - answered) * 1000),
        }
        last_turn[name] = {"worker": assignment.worker_pod, **timings}
        log.info("%s %s %s %s", name, path, assignment.worker_pod, timings)
        return {"case": name, **result, "worker": assignment.worker_pod, "timings": timings}


async def suspend_with_retry(name: str) -> None:
    """An actor that stays awake holds a worker, so do not give up at once.

    A failure is logged rather than raised: the customer still gets the reply,
    and the actor keeps running with its state intact.
    """
    for attempt in range(1, 4):
        try:
            return await substrate.suspend(name)
        except grpc.aio.AioRpcError as e:
            log.warning("suspend %s failed (%d of 3): %s", name, attempt, describe(e))
            await asyncio.sleep(attempt)


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.get("/readyz")
async def readyz() -> dict:
    if not ready:
        raise HTTPException(503, "still setting up")
    return {"ok": True}


@app.post("/cases")
async def open_case(new: NewCase) -> dict:
    golden, error = await substrate.golden_status(settings.template_name)
    if not golden:
        raise HTTPException(503, f"the agent's golden snapshot is not ready yet. {error}".strip())
    name = f"case-{secrets.token_hex(3)}"
    await substrate.create_actor(name, settings.template_name, settings.egress_policy())
    return await run_awake(name, "POST", "/messages", {"text": new.text})


@app.post("/cases/{name}/messages")
async def send_message(name: str, message: Message) -> dict:
    return await run_awake(name, "POST", "/messages", {"text": message.text})


@app.post("/cases/{name}/approval")
async def approve(name: str) -> dict:
    return await run_awake(name, "POST", "/approval")


@app.get("/cases/{name}/state")
async def inspect(name: str) -> dict:
    """Wakes the agent to read its memory."""
    return await run_awake(name, "GET", "/state")


@app.get("/cases")
async def list_cases() -> dict:
    """The fleet view. Does not wake anyone."""
    cases = [
        {
            "case": actor.metadata.name,
            "state": state_name(actor),
            "worker": actor.status.worker_assignment.worker_pod or None,
            "last_turn": last_turn.get(actor.metadata.name),
        }
        for actor in await substrate.list_actors()
        if is_case(actor)
    ]
    golden, error = await substrate.golden_status(settings.template_name)
    return {
        "template": settings.template_name,
        "golden_ready": golden,
        "error": error,
        "cases": cases,
    }


@app.delete("/cases/{name}")
async def close_case(name: str) -> dict:
    async with locks[name]:
        await substrate.delete(name)
    last_turn.pop(name, None)
    return {"case": name, "deleted": True}
