"""The main demo: one refund case, with the agent asleep between every step.

Checks that the agent that wakes up is the same process with the same memory.
"""

import sys

from desk import call, show


def main() -> None:
    print("1. A customer opens a case.")
    turn = call(
        "POST",
        "/cases",
        {"text": "My tent from order NW-1042 arrived with a broken pole. I want a refund."},
    )
    show(turn)
    case, token = turn["case"], turn["state"]["memory_token"]

    print("\n2. The agent is asleep. It holds no pod, only a snapshot in S3.")
    print("  ", next(c for c in call("GET", "/cases")["cases"] if c["case"] == case)["state"])

    print("\n3. The customer asks for news. The agent wakes with its memory.")
    turn = call("POST", f"/cases/{case}/messages", {"text": "Any news on my refund?"})
    show(turn)

    print("\n4. The supervisor approves. The agent wakes, issues the refund, sleeps.")
    turn = call("POST", f"/cases/{case}/approval")
    show(turn)

    state = turn["state"]
    print(f"\nTurns: {state['turns']}, messages in memory: {state['messages_in_memory']}")
    print(f"Notes on disk: {len(state['notes_on_disk'])}, refund: {state['refund']}")
    same = state["memory_token"] == token
    print(f"Same process memory across every sleep: {same}")
    refunded = bool(state["refund"]) and state["refund"]["status"] == "issued"
    sys.exit(0 if same and refunded else 1)


if __name__ == "__main__":
    main()
