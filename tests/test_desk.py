import asyncio

import ateapi_pb2 as pb
import grpc
import pytest
from casedesk import app as desk
from casedesk.config import Settings
from casedesk.substrate import NoWorkerFree, split_bundle, wait_for_worker
from fastapi.testclient import TestClient
from google.protobuf.json_format import ParseDict

IMAGE = "example.com/agent@sha256:" + "0" * 64


def test_template_matches_the_api():
    settings = Settings(agent_image=IMAGE, model_id="m")
    template = ParseDict(settings.template_spec(), pb.ActorTemplate())
    assert template.snapshot_config.preferred_fidelity == pb.SNAPSHOT_FIDELITY_MEMORY
    assert template.resources.limits.memory_bytes == 512 * 1024 * 1024


def test_template_name_follows_the_spec():
    a = Settings(agent_image=IMAGE, model_id="m")
    assert a.template_name == Settings(agent_image=IMAGE, model_id="m").template_name
    assert a.template_name != Settings(agent_image=IMAGE, model_id="n").template_name


def test_egress_policy_allows_only_bedrock_with_an_injected_key():
    policy = ParseDict(Settings(region="us-west-2").egress_policy(), pb.EgressPolicy())
    assert len(policy.rules) == 1
    rule = policy.rules[0].https
    assert list(rule.hostnames) == ["bedrock-runtime.us-west-2.amazonaws.com"]
    header = rule.effects.replace_headers[0]
    assert header.header == "Authorization"
    assert header.credential_uri == "ate-secret://k8s.io/default/casedesk/bedrock-api-key/api-key"


def test_split_bundle():
    pem = "-----BEGIN {0}-----\n{1}\n-----END {0}-----\n"
    bundle = pem.format("PRIVATE KEY", "k") + pem.format("CERTIFICATE", "c") * 2
    key, chain = split_bundle(bundle.encode())
    assert b"PRIVATE KEY" in key
    assert chain.count(b"BEGIN CERTIFICATE") == 2
    with pytest.raises(ValueError):
        split_bundle(chain)


def test_wait_for_worker_queues():
    attempts = 0

    async def resume():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise NoWorkerFree

    asyncio.run(wait_for_worker(resume, timeout=5))
    assert attempts == 3


class FakeSubstrate:
    """Records the calls that the desk makes for one turn."""

    def __init__(
        self, state=pb.ACTOR_STATE_SUSPENDED, fail_request=False, fail_suspends=0, fail_resume=False
    ):
        self.state = state
        self.fail_request = fail_request
        self.fail_suspends = fail_suspends
        self.fail_resume = fail_resume
        self.calls = []

    async def get_actor(self, name):
        return pb.Actor(
            metadata=pb.ResourceMetadata(name=name), status=pb.ActorStatus(state=self.state)
        )

    async def list_actors(self):
        return [await self.get_actor("case-1"), await self.get_actor("golden")]

    async def list_workers(self):
        return [
            pb.Worker(worker_pool=pool, worker_pod=f"{pool}-1", node_name="n")
            for pool in ("case-agents", "other")
        ]

    async def resume(self, name):
        self.calls.append("resume")
        if self.fail_resume:
            raise grpc.aio.AioRpcError(grpc.StatusCode.DEADLINE_EXCEEDED, None, None, "slow")

    async def revert(self, name):
        self.calls.append("revert")

    async def request(self, name, method, path, body):
        self.calls.append("request")
        if self.fail_request:
            raise desk.httpx.ReadTimeout("slow")
        return {"reply": "hi"}

    async def suspend(self, name):
        self.calls.append("suspend")
        if self.fail_suspends:
            self.fail_suspends -= 1
            raise grpc.aio.AioRpcError(grpc.StatusCode.UNAVAILABLE, None, None, "busy")


def turn(monkeypatch, fake):
    monkeypatch.setattr(desk, "substrate", fake)
    desk.locks.clear()
    return asyncio.run(desk.run_awake("case-1", "POST", "/messages", {"text": "x"}))


def test_a_turn_ends_asleep(monkeypatch):
    fake = FakeSubstrate()
    assert turn(monkeypatch, fake)["reply"] == "hi"
    assert fake.calls == ["resume", "request", "suspend"]


def test_a_failed_turn_still_ends_asleep(monkeypatch):
    fake = FakeSubstrate(fail_request=True)
    with pytest.raises(desk.HTTPException):
        turn(monkeypatch, fake)
    assert fake.calls[-1] == "suspend"


def test_a_failed_wake_does_not_stay_awake(monkeypatch):
    fake = FakeSubstrate(fail_resume=True)
    with pytest.raises(grpc.aio.AioRpcError):
        turn(monkeypatch, fake)
    assert fake.calls == ["resume", "suspend"]


def test_suspend_is_retried(monkeypatch):
    fake = FakeSubstrate(fail_suspends=1)
    assert turn(monkeypatch, fake)["reply"] == "hi"
    assert fake.calls.count("suspend") == 2


def test_a_crashed_actor_is_reverted_first(monkeypatch):
    fake = FakeSubstrate(state=pb.ACTOR_STATE_CRASHED)
    turn(monkeypatch, fake)
    assert fake.calls[0] == "revert"


def test_the_page_starts_turns_in_the_background(monkeypatch):
    async def page_turn():
        started = await desk.send_message("case-1", desk.Message(text="x"), wait=False)
        assert started == {"case": "case-1", "started": True}
        await asyncio.gather(*desk.background)
        return await desk.overview("case-1")

    monkeypatch.setattr(desk, "substrate", FakeSubstrate())
    desk.locks.clear()
    desk.chats.clear()
    seen = asyncio.run(page_turn())
    assert [line["who"] for line in seen["chat"]] == ["customer", "agent"]
    assert [worker["pod"] for worker in seen["workers"]] == ["case-agents-1"]
    assert [case["case"] for case in seen["cases"]] == ["case-1"]
    assert seen["stays"][-1]["asleep_at"] is not None
    assert not desk.waiting


def test_a_failed_background_turn_shows_up_in_the_chat(monkeypatch):
    async def page_turn():
        await desk.approve("case-1", wait=False)
        await asyncio.gather(*desk.background)

    monkeypatch.setattr(desk, "substrate", FakeSubstrate(fail_request=True))
    desk.locks.clear()
    desk.chats.clear()
    asyncio.run(page_turn())
    assert [line["who"] for line in desk.chats["case-1"]] == ["supervisor", "error"]


def test_a_case_that_waits_is_shown_as_waiting(monkeypatch):
    monkeypatch.setattr(desk, "substrate", FakeSubstrate())
    monkeypatch.setitem(desk.waiting, "case-1", 1.0)
    assert asyncio.run(desk.overview())["cases"][0]["state"] == "waiting"


def test_the_page_is_served():
    response = TestClient(desk.app).get("/")
    assert response.status_code == 200
    assert "<title>Case desk</title>" in response.text


def test_agents_on_one_worker_get_their_own_rows(monkeypatch):
    monkeypatch.setattr(desk, "settings", Settings(agents_per_worker=2))
    monkeypatch.setattr(desk, "stays", [])
    slots = []
    for _ in range(3):
        slots.append(desk.free_slot("w"))
        desk.stays.append({"worker": "w", "slot": slots[-1], "asleep_at": None})
    assert slots == [0, 1, 0]
    desk.stays[1]["asleep_at"] = 1.0
    assert desk.free_slot("w") == 1
    assert desk.free_slot("other") == 0


def test_a_long_queue_does_not_flood_substrate(monkeypatch):
    class Busy(FakeSubstrate):
        asking = most = 0

        async def resume(self, name):
            self.asking += 1
            self.most = max(self.most, self.asking)
            await asyncio.sleep(0)
            self.asking -= 1

    async def rush():
        await asyncio.gather(*(desk.run_awake(f"case-{i}", "GET", "/state") for i in range(100)))

    fake = Busy()
    monkeypatch.setattr(desk, "substrate", fake)
    monkeypatch.setattr(desk, "front_of_queue", asyncio.Semaphore(8))
    desk.locks.clear()
    asyncio.run(rush())
    assert fake.most == 8
    assert fake.calls.count("suspend") == 100
