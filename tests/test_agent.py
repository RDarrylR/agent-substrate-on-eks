import asyncio

import pytest
from case_agent import Case


def test_refund_needs_approval(tmp_path):
    case = Case(str(tmp_path))
    assert case.issue_refund("NW-1042").startswith("refused")
    assert not case.approve_refund()

    case.request_refund("nw-1042", "broken pole")
    assert case.issue_refund("NW-1042").startswith("refused")

    assert case.approve_refund()
    assert case.issue_refund("NW-1103").startswith("refused")
    assert case.issue_refund("NW-1042") == "refunded $389.00"
    assert case.issue_refund("NW-1042").startswith("refused")


def test_second_refund_request_does_not_replace_the_first(tmp_path):
    case = Case(str(tmp_path))
    case.request_refund("NW-1042", "broken pole")
    case.approve_refund()
    assert "already approved" in case.request_refund("NW-1077", "too warm")
    assert case.refund["order_id"] == "NW-1042"


def test_notes_are_on_disk(tmp_path):
    Case(str(tmp_path)).add_note("broken pole")
    assert Case(str(tmp_path)).notes()[0]["note"] == "broken pole"


def test_memory_token_is_not_set_at_startup(tmp_path):
    # Startup state is cloned into every actor by the golden snapshot
    assert Case(str(tmp_path)).state()["memory_token"] is None


def test_a_failed_turn_leaves_no_trace_in_the_conversation(tmp_path, monkeypatch):
    case = Case(str(tmp_path))

    async def fail(text):
        case.agent.messages.append({"role": "user", "content": [{"text": text}]})
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(case.agent, "invoke_async", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(case.run_turn("hello"))
    assert case.agent.messages == []
