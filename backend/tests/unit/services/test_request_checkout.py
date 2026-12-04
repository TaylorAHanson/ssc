"""What of the requester's chat a request keeps, and who chooses.

The focus-group finding: approvers could read the requester's whole chat. Now a
request keeps the confirmation the requester agreed to, and the chat only when
they clicked "Submit and share this chat". The choice is read from the user's
own message, so a typed "yes" (or anything the model passes) never shares it.
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.agents.events import MessageEvent
from app.api.v1 import requests as requests_api
from app.api.v1.approvals import _map_approval
from app.db import ApprovalModel
from app.db.request import RequestModel
from app.services import request_checkout as rc
from app.tools.execute_workflow import execute_workflow
from tests.factories.request_factory import RequestFactory
from tests.unit.agents.test_runner_stream import _FakeLLMResponse, _FakeTool, _make_runner

ME = "me@example.com"
WF = "workspace_provision"
PARAMS = {
    "business_domain": "supply_chain", "environment": "prod", "cost_center": "CC-1",
    "data_sensitivity": "green", "admin_group": "scm-admins", "justification": "New domain",
    "workspace_name": "ws-supply_chain-prod", "region": "eastus2",
}
SUMMARY = "I have gathered the following:\n\n- **Project**: X\n\nShall I proceed with this request?"


def _history(reply: str):
    return [
        {"role": "user", "content": "Which tables hold my team's salaries?"},
        {"role": "assistant", "content": "Here are some HR tables...", "type": "agent"},
        {"role": "user", "content": "OK, I need a new workspace"},
        {"role": "assistant", "content": "", "type": "agent"},  # a tool-call announcement
        {
            "role": "assistant",
            "content": SUMMARY + '\n\n```suggestions\n["Yes, submit it", "Change a detail"]\n```',
            "type": "agent",
        },
        {"role": "user", "content": reply},
    ]


# ---------------------------------------------------------------------------
# Reading the requester's choice
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "reply, shared",
    [
        (rc.SHARE_LABEL, True),
        (rc.SHARE_LABEL.upper() + ".", True),
        (rc.SUBMIT_LABEL, False),
        ("yes", False),
        ("yes and share my chat", False),
    ],
)
def test_only_the_share_button_shares_the_chat(reply, shared):
    assert rc.wants_to_share(_history(reply)) is shared


def test_no_history_never_shares():
    assert rc.wants_to_share(None) is False
    assert rc.wants_to_share([]) is False


def test_summary_is_the_last_thing_the_assistant_said_without_its_chips():
    out = rc.checkout_summary(_history(rc.SUBMIT_LABEL), shared=False)
    assert out["summary"] == SUMMARY
    assert out["confirmation"] == rc.SUBMIT_LABEL
    assert out["conversation_shared"] is False
    assert out["captured_at"]


def test_shared_transcript_keeps_prose_turns_only():
    history = _history(rc.SHARE_LABEL) + [
        {"role": "tool", "content": '{"rows": [1, 2]}', "tool_call_id": "t1"},
        {"role": "system", "content": "SYSTEM"},
    ]
    out = rc.shareable_transcript(history)
    assert [m["role"] for m in out] == ["user", "assistant", "user", "assistant", "user"]
    assert all("suggestions" not in m["content"] for m in out)
    assert all(set(m) <= {"role", "content", "timestamp"} for m in out)


# ---------------------------------------------------------------------------
# When the buttons appear
# ---------------------------------------------------------------------------
def test_buttons_need_a_prepared_request_and_a_question():
    assert rc.checkout_confirmation(SUMMARY, [], prepared=True, submitted=False) == {
        "submit_label": rc.SUBMIT_LABEL, "share_label": rc.SHARE_LABEL, "hint": rc.HINT,
    }
    assert rc.checkout_confirmation(SUMMARY, [], prepared=False, submitted=False) is None
    assert rc.checkout_confirmation(SUMMARY, [], prepared=True, submitted=True) is None
    assert rc.checkout_confirmation(
        "What's the business justification?", ["Use the dev workspace"], prepared=True, submitted=False
    ) is None
    # A "yes" chip is enough even if the prose doesn't ask in a way we recognise.
    assert rc.checkout_confirmation(
        "Here's the request.", ["Yes, submit it"], prepared=True, submitted=False
    ) is not None


@pytest.mark.parametrize(
    "tool, result, ok, expected",
    [
        ("check_duplicate_requests", {"duplicates": []}, True, True),
        ("preview_access_change", {"proposals": []}, True, True),
        ("check_duplicate_requests", {"error": "x"}, False, False),
        ("execute_workflow", {"status": "possible_duplicates"}, True, True),
        ("execute_workflow", {"success": True, "request_id": "req-1"}, True, False),
        ("search_data_assets", {}, True, False),
    ],
)
def test_checkout_signals(tool, result, ok, expected):
    assert rc.is_checkout_signal(tool, result, ok=ok) is expected


def test_message_event_carries_the_buttons():
    ev = MessageEvent(content="x", confirmation={"submit_label": "a", "share_label": "b"})
    assert ev.model_dump()["confirmation"] == {"submit_label": "a", "share_label": "b"}


@pytest.mark.asyncio
async def test_runner_offers_buttons_after_preparing_and_drops_the_yes_chip(monkeypatch):
    monkeypatch.setattr("app.agents.runner.suggestions_enabled", lambda: True)
    check = _FakeTool("check_duplicate_requests", {"duplicates": []})
    runner = _make_runner(
        tools=[check],
        scripted=[
            _FakeLLMResponse(tool_calls=[{
                "id": "tc-1", "type": "function",
                "function": {"name": "check_duplicate_requests", "arguments": {}},
            }]),
            _FakeLLMResponse(
                content=SUMMARY + '\n\n```suggestions\n["Yes, submit it", "Change a detail"]\n```'
            ),
        ],
    )
    events = [ev async for ev in runner.run_stream(query="That's everything")]
    [msg] = [ev for ev in events if isinstance(ev, MessageEvent)]
    assert msg.confirmation and msg.confirmation["share_label"] == rc.SHARE_LABEL
    assert msg.suggestions == ["Change a detail"]


@pytest.mark.asyncio
async def test_runner_offers_no_buttons_on_an_ordinary_reply():
    runner = _make_runner(tools=[], scripted=[_FakeLLMResponse(content="Shall I proceed?")])
    events = [ev async for ev in runner.run_stream(query="hi")]
    [msg] = [ev for ev in events if isinstance(ev, MessageEvent)]
    assert msg.confirmation is None


def test_the_prompt_names_the_buttons_it_is_told_about():
    from app.agents import prompts

    text = "\n".join(v for v in vars(prompts).values() if isinstance(v, str))
    assert rc.SUBMIT_LABEL in text and rc.SHARE_LABEL in text


# ---------------------------------------------------------------------------
# What execute_workflow stores
# ---------------------------------------------------------------------------
@pytest.fixture
def db(db_session, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "DUPLICATE_CHECK_ENABLED", False, raising=False)
    with patch("app.tools.execute_workflow.get_db", side_effect=lambda: iter([db_session])):
        yield db_session


@pytest.mark.asyncio
async def test_a_plain_submit_keeps_the_summary_and_no_chat(db):
    out = await execute_workflow.execute(
        workflow_type=WF, parameters=PARAMS, _user_email=ME,
        conversation_history=_history(rc.SUBMIT_LABEL),
    )
    assert out["success"] is True and out["chat_shared_with_approvers"] is False
    req = db.get(RequestModel, out["request_id"])
    assert req.conversation is None
    assert req.request_summary["summary"] == SUMMARY
    assert req.request_summary["conversation_shared"] is False


@pytest.mark.asyncio
async def test_the_share_button_keeps_the_chat_without_tool_output(db):
    history = _history(rc.SHARE_LABEL) + [{"role": "tool", "content": "{}", "tool_call_id": "t"}]
    out = await execute_workflow.execute(
        workflow_type=WF, parameters=PARAMS, _user_email=ME, conversation_history=history,
    )
    assert out["chat_shared_with_approvers"] is True
    req = db.get(RequestModel, out["request_id"])
    assert req.request_summary["conversation_shared"] is True
    assert [m["role"] for m in req.conversation] == ["user", "assistant", "user", "assistant", "user"]


@pytest.mark.asyncio
async def test_a_call_without_a_chat_stores_neither(db):
    out = await execute_workflow.execute(workflow_type=WF, parameters=PARAMS, _user_email=ME)
    req = db.get(RequestModel, out["request_id"])
    assert req.conversation is None and req.request_summary is None


# ---------------------------------------------------------------------------
# What approvers and requesters are shown
# ---------------------------------------------------------------------------
def _approval(db, req):
    a = ApprovalModel(
        id=f"ap-{req.id}", request_id=req.id, approval_type="data_owner",
        requested_by_email=ME, status="pending",
    )
    db.add(a)
    db.commit()
    return a


CHAT = [{"role": "user", "content": "unrelated question"}]


def test_an_unshared_chat_is_never_shown_even_if_stored(db_session):
    req = RequestFactory.create(
        db_session, type=WF, requester_email=ME, conversation=CHAT,
        request_summary={"summary": "s", "confirmation": "Submit request", "conversation_shared": False},
    )
    assert rc.visible_conversation(req) is None
    mapped = _map_approval(_approval(db_session, req), req)
    assert mapped.requestConversation is None
    assert mapped.requestSummary["summary"] == "s"
    formatted = requests_api._format_request(req, db_session)
    assert formatted.conversation is None
    assert formatted.requestSummary["summary"] == "s"


def test_a_shared_chat_is_shown(db_session):
    req = RequestFactory.create(
        db_session, type=WF, requester_email=ME, conversation=CHAT,
        request_summary={"summary": "s", "conversation_shared": True},
    )
    assert _map_approval(_approval(db_session, req), req).requestConversation == CHAT
    assert requests_api._format_request(req, db_session).conversation == CHAT


def test_older_requests_still_render_their_chat(db_session):
    req = RequestFactory.create(db_session, type=WF, requester_email=ME, conversation=CHAT)
    assert rc.visible_conversation(req) == CHAT
    formatted = requests_api._format_request(req, db_session)
    assert formatted.conversation == CHAT and formatted.requestSummary is None


def test_visible_conversation_tolerates_objects_without_the_column():
    assert rc.visible_conversation(SimpleNamespace(conversation=CHAT)) == CHAT


@pytest.mark.parametrize("chip, expected", [
    ("Yes, submit it", True),
    ("Permanent, dev only, submit it", True),
    ("Go ahead with dev", True),
    ("Make it temporary", False),
    ("Change a detail", False),
    ("Don't submit yet", False),
    ("Check duplicates before I submit", False),
])
def test_a_chip_that_submits_counts_as_a_yes(chip, expected):
    """Any chip that would submit is replaced by the buttons, so the share choice can't be skipped."""
    assert rc.is_confirm_chip(chip) is expected


def _call(call_id, name):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}]}


def _result(call_id, content):
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def test_a_request_prepared_in_an_earlier_turn_still_gets_the_buttons():
    """Prepare, ask a question, then "Shall I submit?" next turn without re-running the checks."""
    history = [
        {"role": "user", "content": "data-eng needs read access to sales"},
        _call("a", "check_duplicate_requests"), _result("a", '{"matches": []}'),
        _call("b", "preview_access_change"), _result("b", '{"report_markdown": "x" …[truncated'),
        {"role": "assistant", "content": "Dev or prd?"},
        {"role": "user", "content": "dev only"},
    ]
    assert rc.prepared_in_history(history) is True


def test_a_submitted_request_needs_preparing_again():
    history = [
        _call("a", "check_duplicate_requests"), _result("a", '{"matches": []}'),
        _call("b", "execute_workflow"), _result("b", '{"request_id": "req-1", "status": "pending"}'),
    ]
    assert rc.prepared_in_history(history) is False


def test_a_failed_check_does_not_count_and_no_history_means_no_buttons():
    assert rc.prepared_in_history([_call("a", "preview_access_change"), _result("a", "Tool error: boom")]) is False
    assert rc.prepared_in_history(None) is False


@pytest.mark.parametrize("reply", [
    "Nothing has been submitted yet. When you're ready, use the **Submit request** button.",
    "Here's the final version. When you’re ready to submit, say so.",
    "Shall I submit this request?",
])
def test_replies_that_point_at_the_buttons_get_them(reply):
    assert rc.checkout_confirmation(reply, [], prepared=True, submitted=False) is not None
