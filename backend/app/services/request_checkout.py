"""
The confirm step before a request is submitted, and what of the chat it keeps.

Requests used to store the requester's whole chat, and every approver could read
it: questions about other tables, earlier ideas, anything said before the request
came up. Now a request keeps only the confirmation the requester agreed to (the
summary the assistant showed and their reply), unless they choose to share the
chat by clicking "Submit and share this chat".

The choice is the user's, not the model's:

* The runner offers the two buttons (``checkout_confirmation``) when the turn
  prepared a submission and the reply asks to go ahead. The labels live here and
  travel on ``MessageEvent.confirmation``, so the UI never hardcodes them.
* A click sends its label as the user's message. ``wants_to_share`` reads that
  message from the injected history (never a model-supplied argument), so a
  typed "yes" submits without sharing and the model can't share on its own.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from app.agents.suggestions import split_suggestions

SUBMIT_LABEL = "Submit request"
SHARE_LABEL = "Submit and share this chat"
HINT = (
    "Approvers see the summary above. Sharing adds this chat so they have more "
    "context. To change something, type it below."
)

# Tools whose successful result means "a submission is ready to confirm".
_CHECKOUT_TOOLS = frozenset({"check_duplicate_requests", "preview_access_change"})
SUBMIT_TOOL = "execute_workflow"

# The reply asks to go ahead ("Shall I proceed with this request?").
_ASKS_TO_PROCEED = re.compile(
    r"\b(?:shall|should|can|may)\s+i\s+(?:go\s+ahead|proceed|submit|file|send|request|raise)"
    r"|\b(?:want|like)\s+me\s+to\s+(?:go\s+ahead|proceed|submit|file|send|request|raise)"
    r"|\bready\s+(?:for\s+me\s+)?to\s+(?:submit|send|file)"
    r"|\b(?:submit|proceed|send)\s+(?:it|this|the\s+request|anyway)\s*\?"
    r"|\bproceed\s*\?"
    # Told about the buttons, the agent often points at them instead of asking.
    r"|\buse\s+the\s+(?:\*\*)?submit\s+request\b"
    r"|\bnothing\s+(?:has\s+been|is|was)\s+submitted\s+yet\b"
    r"|\bwhen\s+you(?:'|’)?re\s+ready\s+to\s+submit\b",
    re.IGNORECASE,
)
# A model chip that is itself a "yes": replaced by the buttons, not shown twice.
_CONFIRM_CHIP = re.compile(
    r"^(?:yes|yep|ok(?:ay)?|sure|submit|proceed|go\s+ahead|confirm|file\s+it|send\s+it)\b",
    re.IGNORECASE,
)
# A chip that submits even though it doesn't start with a yes ("Permanent, dev
# only, submit it"). Left in place, clicking it would submit without ever
# offering the share choice, so it is treated as a yes and replaced too.
_SUBMITS_CHIP = re.compile(r"\b(?:submit|go\s+ahead|file\s+it|send\s+it)\b", re.IGNORECASE)
_HOLDS_OFF = re.compile(r"\b(?:don'?t|do\s+not|not\s+yet|hold|wait|cancel|before)\b", re.IGNORECASE)
_NORMALIZE = re.compile(r"[^a-z0-9 ]+")

# Shared transcripts drop anything that isn't the conversation itself.
_MAX_MESSAGE_CHARS = 8000
_MAX_SHARED_MESSAGES = 200


def is_checkout_signal(tool_name: str, result: Any, *, ok: bool) -> bool:
    """Whether this tool result means a submission is ready for the user's yes."""
    if not ok:
        return False
    if tool_name in _CHECKOUT_TOOLS:
        return True
    return (
        tool_name == SUBMIT_TOOL
        and isinstance(result, dict)
        and result.get("status") == "possible_duplicates"
    )


def is_submission(tool_name: str, result: Any, *, ok: bool) -> bool:
    """Whether this tool result is a request that was actually submitted."""
    return (
        ok
        and tool_name == SUBMIT_TOOL
        and isinstance(result, dict)
        and bool(result.get("request_id"))
    )


def prepared_in_history(history: Optional[List[Any]]) -> bool:
    """Whether an earlier turn prepared a request that hasn't been submitted since.

    The usual flow spans turns: the agent prepares the request (duplicate check,
    preview), asks a question or two, and only presents the final "Shall I
    submit?" after the user answers, without re-running those tools. Looking
    only at the current turn missed exactly that reply, so the buttons never
    appeared and a typed or chip "yes" skipped the share choice.
    """
    if not history:
        return False
    names: Dict[str, str] = {}
    for m in history:
        if not isinstance(m, dict):
            continue
        for tc in m.get("tool_calls") or []:
            fn = (tc or {}).get("function") or {}
            if tc.get("id") and fn.get("name"):
                names[tc["id"]] = fn["name"]
    prepared = False
    for m in history:
        if not isinstance(m, dict) or m.get("role") != "tool":
            continue
        name = names.get(m.get("tool_call_id") or "")
        if not name:
            continue
        content = m.get("content") if isinstance(m.get("content"), str) else ""
        failed = content.lstrip().startswith(("Tool error", "Error:"))
        result: Any = None
        try:
            result = json.loads(content)
        except ValueError:
            # Long results are replayed cut short, so not valid JSON. A preview
            # that ran fine still counts; it just can't be a submission, which
            # needs the request id.
            result = None
        ok = not failed and not (isinstance(result, dict) and result.get("error"))
        if is_submission(name, result, ok=ok):
            prepared = False
        elif is_checkout_signal(name, result, ok=ok):
            prepared = True
    return prepared


def is_confirm_chip(text: str) -> bool:
    """Whether clicking this suggestion chip would tell the agent to submit."""
    chip = (text or "").strip()
    if _CONFIRM_CHIP.match(chip):
        return True
    return bool(_SUBMITS_CHIP.search(chip)) and not _HOLDS_OFF.search(chip)


def checkout_confirmation(
    final_text: str,
    suggestions: Optional[Iterable[str]],
    *,
    prepared: bool,
    submitted: bool,
) -> Optional[Dict[str, str]]:
    """The submit buttons for this reply, or ``None`` when it isn't a confirm step."""
    if not prepared or submitted or not final_text:
        return None
    chips = list(suggestions or [])
    if not (_ASKS_TO_PROCEED.search(final_text) or any(is_confirm_chip(s) for s in chips)):
        return None
    return {"submit_label": SUBMIT_LABEL, "share_label": SHARE_LABEL, "hint": HINT}


def _normalized(text: str) -> str:
    return " ".join(_NORMALIZE.sub(" ", (text or "").lower()).split())


def _text_of(message: Dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # content parts
        return " ".join(
            str(p.get("text") or "") for p in content if isinstance(p, dict)
        )
    return ""


def _role(message: Dict[str, Any]) -> str:
    role = message.get("role") or message.get("type") or ""
    return "assistant" if role in ("assistant", "agent") else str(role)


def _latest_user_index(history: List[Any]) -> Optional[int]:
    for i in range(len(history) - 1, -1, -1):
        m = history[i]
        if isinstance(m, dict) and _role(m) == "user":
            return i
    return None


def wants_to_share(history: Optional[List[Any]]) -> bool:
    """Whether the requester's latest message is the "share this chat" button."""
    if not history:
        return False
    idx = _latest_user_index(history)
    if idx is None:
        return False
    return _normalized(_text_of(history[idx])) == _normalized(SHARE_LABEL)


def _prose(message: Dict[str, Any]) -> str:
    text = _text_of(message)
    if _role(message) == "assistant":
        text, _ = split_suggestions(text)
    return text.strip()


def checkout_summary(history: Optional[List[Any]], *, shared: bool) -> Optional[Dict[str, Any]]:
    """What the requester agreed to: the assistant's last message and their reply.

    ``None`` when there is no chat to read (an MCP or API submission).
    """
    if not history:
        return None
    idx = _latest_user_index(history)
    if idx is None:
        return None
    summary = ""
    for m in reversed(history[:idx]):
        if isinstance(m, dict) and _role(m) == "assistant":
            summary = _prose(m)
            if summary:
                break
    return {
        "summary": summary[:_MAX_MESSAGE_CHARS],
        "confirmation": _prose(history[idx])[:_MAX_MESSAGE_CHARS],
        "conversation_shared": bool(shared),
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }


def shareable_transcript(history: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """User and assistant turns only: no tool output, reasoning or suggestion blocks."""
    out: List[Dict[str, Any]] = []
    for m in history or []:
        if not isinstance(m, dict):
            continue
        role = _role(m)
        if role not in ("user", "assistant"):
            continue
        text = _prose(m)
        if not text:
            continue  # tool-call announcements carry no prose
        entry: Dict[str, Any] = {"role": role, "content": text[:_MAX_MESSAGE_CHARS]}
        if m.get("timestamp"):
            entry["timestamp"] = str(m["timestamp"])
        out.append(entry)
    return out[-_MAX_SHARED_MESSAGES:]


def visible_conversation(request_model: Any) -> Optional[List[Dict[str, Any]]]:
    """The chat to show on a request: shared ones, and requests from before sharing was a choice.

    A request with a ``request_summary`` that says it wasn't shared never shows a
    chat, even if one is somehow stored on the row.
    """
    summary = getattr(request_model, "request_summary", None)
    if isinstance(summary, dict) and not summary.get("conversation_shared"):
        return None
    return getattr(request_model, "conversation", None)


__all__ = [
    "HINT",
    "SHARE_LABEL",
    "SUBMIT_LABEL",
    "SUBMIT_TOOL",
    "checkout_confirmation",
    "checkout_summary",
    "is_checkout_signal",
    "is_confirm_chip",
    "is_submission",
    "shareable_transcript",
    "visible_conversation",
    "wants_to_share",
]
