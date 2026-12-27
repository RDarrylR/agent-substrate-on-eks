"""One support case, one Strands agent.

Everything about the case lives in this process: the conversation is in memory
(`agent.messages`) and the case notes are a file on local disk. There is no
session store. Agent Substrate snapshots both when the actor is suspended.
"""

import json
import os
import secrets
import time
from pathlib import Path

from botocore.config import Config
from strands import Agent, tool
from strands.models import BedrockModel

SYSTEM_PROMPT = """You are a support agent for Northwind Outfitters, an online camping store.
You own exactly one support case from start to finish.

- Look up the order before you say anything about it.
- Save a case note whenever you learn a fact that matters later.
- A refund needs a human supervisor's approval. Call request_refund first, tell
  the customer it is with a supervisor, and stop. Call issue_refund only after
  you are told that the refund was approved.
- Keep replies under 80 words."""

ORDERS = {
    "NW-1042": {"item": "Alpine 2 tent", "total_usd": 389.00, "status": "delivered"},
    "NW-1077": {"item": "Down sleeping bag", "total_usd": 249.00, "status": "delivered"},
    "NW-1103": {"item": "Camp stove", "total_usd": 89.00, "status": "in transit"},
}

# The real credential never enters this process. The Substrate egress gateway
# replaces this header value on the way out to Bedrock.
PLACEHOLDER_API_KEY = "placeholder-replaced-by-egress-gateway"


def build_model() -> BedrockModel:
    """Create the Bedrock client.

    Called once per turn rather than once per process. A pooled connection does
    not survive a suspend, and the gateway's trust bundle can rotate while the
    actor sleeps, so a long-lived client would hold on to stale versions of both.
    """
    return BedrockModel(
        model_id=os.environ["BEDROCK_MODEL_ID"],
        region_name=os.environ["AWS_REGION"],
        endpoint_url=os.environ.get("BEDROCK_ENDPOINT_URL") or None,
        api_key=PLACEHOLDER_API_KEY,
        max_tokens=1024,
        boto_client_config=Config(
            connect_timeout=10,
            read_timeout=120,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


class Case:
    def __init__(self, work_dir: str = "/work"):
        self.notes_file = Path(work_dir) / "notes.jsonl"
        self.turns = 0
        self.refund: dict | None = None
        # Set on the first turn, not here. Actors are cloned from a snapshot
        # taken after startup, so a value made here is the same in all of them.
        self.memory_token: str | None = None
        self.agent = Agent(
            model=build_model(),
            system_prompt=SYSTEM_PROMPT,
            tools=self._tools(),
            callback_handler=None,
        )

    def _tools(self) -> list:
        @tool
        def look_up_order(order_id: str) -> dict:
            """Look up an order by its ID, for example NW-1042."""
            return ORDERS.get(order_id.strip().upper(), {"error": "order not found"})

        @tool
        def save_note(note: str) -> str:
            """Save a short fact about this case to the case notes."""
            self.add_note(note)
            return "saved"

        @tool
        def request_refund(order_id: str, reason: str) -> str:
            """Ask a human supervisor to approve a full refund for an order."""
            return self.request_refund(order_id, reason)

        @tool
        def issue_refund(order_id: str) -> str:
            """Issue a refund that a supervisor has already approved."""
            return self.issue_refund(order_id)

        return [look_up_order, save_note, request_refund, issue_refund]

    # ---- Case state. The approval rule is enforced here, not in the prompt. ----

    def add_note(self, note: str) -> None:
        self.notes_file.parent.mkdir(parents=True, exist_ok=True)
        with self.notes_file.open("a") as f:
            f.write(json.dumps({"at": int(time.time()), "note": note}) + "\n")

    def notes(self) -> list[dict]:
        if not self.notes_file.exists():
            return []
        return [json.loads(line) for line in self.notes_file.read_text().splitlines()]

    def request_refund(self, order_id: str, reason: str) -> str:
        order_id = order_id.strip().upper()
        order = ORDERS.get(order_id)
        if order is None:
            return "order not found"
        if self.refund is not None:
            return f"a refund for {self.refund['order_id']} is already {self.refund['status']}"
        self.refund = {
            "order_id": order_id,
            "amount_usd": order["total_usd"],
            "reason": reason,
            "status": "waiting for approval",
        }
        return "sent to a supervisor for approval"

    def approve_refund(self) -> bool:
        if self.refund is None or self.refund["status"] != "waiting for approval":
            return False
        self.refund["status"] = "approved"
        return True

    def issue_refund(self, order_id: str) -> str:
        if (
            self.refund is None
            or self.refund["order_id"] != order_id.strip().upper()
            or self.refund["status"] != "approved"
        ):
            return "refused: a supervisor has not approved a refund for this order"
        self.refund["status"] = "issued"
        return f"refunded ${self.refund['amount_usd']:.2f}"

    # ---- One turn ----

    async def run_turn(self, text: str) -> str:
        if self.memory_token is None:
            self.memory_token = secrets.token_hex(4)
        self.turns += 1
        self.agent.model = build_model()
        history = len(self.agent.messages)
        try:
            result = await self.agent.invoke_async(text)
        except Exception:
            # Forget the half-finished turn, or it would break the next one
            del self.agent.messages[history:]
            raise
        return str(result).strip()

    def state(self) -> dict:
        return {
            "memory_token": self.memory_token,
            "turns": self.turns,
            "messages_in_memory": len(self.agent.messages),
            "notes_on_disk": self.notes(),
            "refund": self.refund,
        }
