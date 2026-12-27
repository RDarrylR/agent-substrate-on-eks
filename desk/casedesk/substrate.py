"""A thin client for the Agent Substrate API and its router."""

import asyncio
import re
import ssl
from pathlib import Path

import ateapi_pb2 as pb
import ateapi_pb2_grpc
import grpc
import httpx
from google.protobuf.json_format import ParseDict

API = "api.ate-system.svc:443"
ROUTER = "https://atenet-router.ate-system.svc"
CREDENTIAL_BUNDLE = Path("/run/substrate/credential-bundle.pem")
CA_FILE = Path("/run/substrate/ca.pem")

# The router gives up on a response after five minutes
REQUEST_TIMEOUT = 300

PEM_BLOCK = re.compile(rb"-----BEGIN ([A-Z ]+)-----.*?-----END \1-----\n?", re.DOTALL)


class NoWorkerFree(Exception):
    """Every worker already hosts a running actor."""


def split_bundle(bundle: bytes) -> tuple[bytes, bytes]:
    """Split a pod certificate bundle into its private key and its chain."""
    key, chain = b"", b""
    for match in PEM_BLOCK.finditer(bundle):
        if match.group(1).endswith(b"PRIVATE KEY"):
            key = match.group(0)
        else:
            chain += match.group(0)
    if not key or not chain:
        raise ValueError(f"{CREDENTIAL_BUNDLE} needs a private key and a certificate")
    return key, chain


class Substrate:
    def __init__(self, atespace: str, resume_timeout: float = 180):
        self.atespace = atespace
        self.resume_timeout = resume_timeout
        self._stub = None
        self._channel = None
        self._loaded_at = 0.0
        self._tls: ssl.SSLContext | None = None

    # ---- Connection. The kubelet rotates the certificate, so watch the file. ----

    async def _refresh(self) -> None:
        mtime = CREDENTIAL_BUNDLE.stat().st_mtime
        if self._stub is not None and mtime == self._loaded_at:
            return
        key, chain = split_bundle(CREDENTIAL_BUNDLE.read_bytes())
        credentials = grpc.ssl_channel_credentials(CA_FILE.read_bytes(), key, chain)
        old = self._channel
        self._channel = grpc.aio.secure_channel(API, credentials)
        self._stub = ateapi_pb2_grpc.ControlStub(self._channel)
        self._tls = ssl.create_default_context(cafile=str(CA_FILE))
        self._tls.load_cert_chain(str(CREDENTIAL_BUNDLE))
        self._loaded_at = mtime
        if old is not None:
            await old.close(grace=60)

    async def _call(self, method: str, request, timeout: float = 30):
        await self._refresh()
        return await getattr(self._stub, method)(request, timeout=timeout, wait_for_ready=True)

    def _ref(self, name: str) -> pb.ObjectRef:
        return pb.ObjectRef(atespace=self.atespace, name=name)

    # ---- One-time setup ----

    async def ensure_atespace(self) -> None:
        atespace = pb.Atespace(metadata=pb.ResourceMetadata(name=self.atespace))
        await self._create("CreateAtespace", pb.CreateAtespaceRequest(atespace=atespace))

    async def ensure_template(self, name: str, spec: dict) -> None:
        template = ParseDict(spec, pb.ActorTemplate())
        template.metadata.atespace = self.atespace
        template.metadata.name = name
        await self._create(
            "CreateActorTemplate", pb.CreateActorTemplateRequest(actor_template=template)
        )

    async def _create(self, method: str, request) -> None:
        try:
            await self._call(method, request)
        except grpc.aio.AioRpcError as e:
            if e.code() != grpc.StatusCode.ALREADY_EXISTS:
                raise

    async def golden_status(self, template: str) -> tuple[bool, str]:
        """Is the template's golden snapshot taken, and if not, what went wrong?"""
        found = await self._call(
            "GetActorTemplate", pb.GetActorTemplateRequest(actor_template=self._ref(template))
        )
        golden = found.status.golden_snapshot_status
        return golden.HasField("golden_tag"), golden.error_message

    # ---- Actors ----

    async def create_actor(self, name: str, template: str, egress_policy: dict) -> None:
        actor = pb.Actor(
            metadata=pb.ResourceMetadata(atespace=self.atespace, name=name),
            actor_template=self._ref(template),
        )
        await self._call("CreateActor", pb.CreateActorRequest(actor=actor))
        policy = ParseDict(egress_policy, pb.EgressPolicy())
        policy.metadata.atespace = self.atespace
        await self._call(
            "CreateActorEgressPolicy",
            pb.CreateActorEgressPolicyRequest(actor=self._ref(name), egress_policy=policy),
        )

    async def get_actor(self, name: str) -> pb.Actor:
        return await self._call("GetActor", pb.GetActorRequest(actor=self._ref(name)))

    async def list_actors(self) -> list[pb.Actor]:
        actors, token = [], ""
        while True:
            page = await self._call(
                "ListActors",
                pb.ListActorsRequest(
                    atespace=self.atespace, options=pb.ListOptions(page_token=token)
                ),
            )
            actors += page.actors
            token = page.next_page_token
            if not token:
                return actors

    async def list_workers(self) -> list[pb.Worker]:
        """Every worker of the install. There are few, so one page is enough."""
        return list((await self._call("ListWorkers", pb.ListWorkersRequest())).workers)

    async def resume(self, name: str) -> None:
        try:
            await self._call(
                "ResumeActor",
                pb.ResumeActorRequest(actor=self._ref(name)),
                timeout=self.resume_timeout,
            )
        except grpc.aio.AioRpcError as e:
            if e.code() == grpc.StatusCode.RESOURCE_EXHAUSTED:
                raise NoWorkerFree from e
            raise

    async def suspend(self, name: str) -> None:
        """Returns once the snapshot is in object storage, not just on the node."""
        await self._call(
            "SuspendActor",
            pb.SuspendActorRequest(
                actor=self._ref(name),
                options=pb.SuspendOptions(mode=pb.DURABILITY_MODE_SYNCHRONOUS),
            ),
            timeout=300,
        )

    async def revert(self, name: str) -> None:
        """Bring a crashed actor back to its last snapshot."""
        await self._call("RevertActor", pb.RevertActorRequest(actor=self._ref(name)), timeout=60)

    async def delete(self, name: str) -> None:
        await self._call("DeleteActor", pb.DeleteActorRequest(actor=self._ref(name)), timeout=60)

    async def request(self, name: str, method: str, path: str, body: dict | None = None) -> dict:
        """Send one HTTP request to an actor through the router."""
        await self._refresh()
        async with httpx.AsyncClient(verify=self._tls, timeout=REQUEST_TIMEOUT) as client:
            response = await client.request(
                method,
                ROUTER + path,
                json=body,
                headers={"ate-target-actor": f"{self.atespace}/{name}"},
            )
        response.raise_for_status()
        return response.json()


async def wait_for_worker(resume, timeout: float) -> None:
    """Queue for a worker. This is what lets cases outnumber workers."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        try:
            return await resume()
        except NoWorkerFree:
            if asyncio.get_running_loop().time() >= deadline:
                raise
            await asyncio.sleep(0.5)
