"""
Agent API endpoints for conversation handling.
"""
from fastapi import APIRouter, HTTPException, Request, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field as PydanticField
from typing import List, Optional, Dict, Any, AsyncIterator
from app.agents.events import (
    DoneEvent,
    ErrorEvent,
    MessageEvent,
    RouteEvent,
    StatusEvent,
    serialize_sse,
)
from app.agents.prompts import (
    get_agent_prompt,
    AGENT_TOOLS,
    get_onboarding_suggestions_messages,
    default_onboarding_suggestions,
)
from app.agents.runner import AgentRunner
from app.agents.suggestions import with_suggestions_block
from app.core.config import settings
from app.core.feature_flags import is_feature_enabled
from app.model_serving.agent_llm import AgentLLMClient
from app.api import deps
from app.api.deps import get_current_user
from app.models.user import User
from app.services.tool_registry_service import (
    DEFAULT_AUTHORING_TOOL_NAMES,
    WORKFLOW_ONLY_TOOL_NAMES,
    ToolRegistryService,
)
from app.services.user_context import (
    derive_persona,
    get_user_context,
    render_user_context_block,
    warm_user_context,
)
from app.services import chat_session_service as chat_sessions
from sqlalchemy.orm import Session
import logging
import json
import re

logger = logging.getLogger(__name__)

router = APIRouter()


def _legacy_visible_tools(current_user: User, surface: str) -> List[Any]:
    """Static fallback used only if the dynamic registry can't be consulted.

    Mirrors the pre-registry behavior: filter ``AGENT_TOOLS`` by ``required_role``
    and, in the workflow-authoring surface, the authoring whitelist. The registry
    is the source of truth; this exists purely so a transient DB error never leaves
    the agent with no tools.
    """
    is_authoring = surface == "workflow"
    out: List[Any] = []
    for tool in AGENT_TOOLS:
        capability = getattr(tool, "required_capability", None)
        if capability and not current_user.can(capability):
            continue
        role = getattr(tool, "required_role", None)
        if not capability and role and not current_user.has_role(role):
            continue
        if not getattr(tool, "is_available", lambda: True)():
            continue
        name = getattr(tool, "name", "")
        if is_authoring:
            if name not in DEFAULT_AUTHORING_TOOL_NAMES:
                continue
        elif name in WORKFLOW_ONLY_TOOL_NAMES:
            # Keep workflow build/preview/publish tools out of the EDH surface.
            continue
        out.append(tool)
    return out


def _resolve_visible_tools(db: Session, current_user: User, surface: str) -> List[Any]:
    """Tools the given agent surface should expose for ``current_user``.

    Consults the dynamic Tool Registry (data-driven per-surface + per-role gating,
    including MCP-discovered tools). Falls back to the static gating only on error.
    """
    try:
        return ToolRegistryService.resolve_tools_for_surface(db, surface, current_user)
    except Exception as e:  # noqa: BLE001 - never break the agent on a registry hiccup
        logger.warning(
            "Tool registry resolution failed (%s); falling back to static gating", e
        )
        return _legacy_visible_tools(current_user, surface)

def _extract_json_instructions(message: str) -> Optional[Dict[str, Any]]:
    """Extract JSON instructions from agent message if present."""
    # Look for JSON code blocks in the message - handle nested braces
    json_pattern = r'```json\s*(\{(?:[^{}]|(?:\{[^{}]*\}))*\})\s*```'
    matches = re.findall(json_pattern, message, re.DOTALL | re.IGNORECASE)
    
    if not matches:
        json_pattern = r'```\s*(\{(?:[^{}]|(?:\{[^{}]*\}))*\})\s*```'
        matches = re.findall(json_pattern, message, re.DOTALL)
    
    if not matches:
        code_block_pattern = r'```(?:json)?\s*(\{.*?\})\s*```'
        matches = re.findall(code_block_pattern, message, re.DOTALL | re.IGNORECASE)
    
    for match in matches:
        try:
            data = json.loads(match.strip())
            if isinstance(data, dict) and data.get("action") == "route_to_form":
                return data
        except json.JSONDecodeError:
            if '"action"' in match and '"route_to_form"' in match:
                try:
                    start = match.find('{')
                    if start != -1:
                        brace_count = 0
                        end = start
                        for i, char in enumerate(match[start:], start):
                            if char == '{': brace_count += 1
                            elif char == '}':
                                brace_count -= 1
                                if brace_count == 0:
                                    end = i + 1
                                    break
                        if end > start:
                            json_str = match[start:end]
                            data = json.loads(json_str)
                            if isinstance(data, dict) and data.get("action") == "route_to_form":
                                return data
                except: continue
    return None

def _clean_message_remove_json(message: str) -> str:
    """Remove JSON code blocks from message, leaving only the text."""
    cleaned = re.sub(r'```json\s*\{.*?\}\s*```', '', message, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'```\s*\{.*?\}\s*```', '', cleaned, flags=re.DOTALL)
    cleaned = re.sub(r'\n\s*\n\s*\n', '\n\n', cleaned)
    return cleaned.strip()

class ChatMessage(BaseModel):
    id: str
    type: str  # 'user' | 'agent' | 'tool'
    content: str
    timestamp: str
    # Optional metadata used when the UI replays a tool result back to
    # the runner (after a pending-poll completes). The runner injects
    # these into the synthetic ``tool`` message so the LLM can see the
    # original assistant tool-call linkage.
    tool_call_id: Optional[str] = None
    name: Optional[str] = None
    # Optional ``tool_calls`` block carried on a ``type='agent'`` (i.e.
    # assistant) message so the chat completion request preserves the
    # ``user → assistant(tool_calls) → tool → ...`` linkage required by
    # the model serving endpoint. The UI synthesizes this entry in
    # ``ChatView.buildHistory`` immediately before each replayed tool
    # result. Without it, the endpoint rejects the request with
    # ``messages with role 'tool' must be a response to a preceding
    # message with 'tool_calls'``.
    tool_calls: Optional[List[Dict[str, Any]]] = None
    # The next-step chips this agent turn offered. Folded back into the
    # assistant message for the model; see ``with_suggestions_block``.
    suggestions: Optional[List[str]] = None

class ConversationRequest(BaseModel):
    query: str
    conversation_history: Optional[List[ChatMessage]] = None
    context: Optional[Dict[str, Any]] = None
    # The server-side transcript this turn belongs to. When set and
    # ``conversation_history`` is omitted, history is loaded from the stored
    # session instead of being replayed by the client. ``conversation_history``
    # still wins when both are present, so the frontend can adopt server-side
    # sessions without the two sides having to deploy together.
    session_id: Optional[str] = None

class FollowUpQuestion(BaseModel):
    id: str
    question: str
    type: str  # 'text' | 'radio' | 'multi-select'
    options: Optional[List[str]] = None
    required: bool

class AgentResponse(BaseModel):
    message: str
    follow_up_questions: Optional[List[FollowUpQuestion]] = None
    form_route: Optional[Dict[str, str]] = None
    requires_more_info: bool = True
    suggestions: Optional[List[str]] = None
    # Submit buttons for a reply that asks to confirm a request (see MessageEvent).
    confirmation: Optional[Dict[str, str]] = None

@router.get("/tools")
def get_agent_tools(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """Get list of agent tools for the unified (EDH) chat, gated by the registry."""
    tools = _resolve_visible_tools(db, current_user, "edh")
    visible_tools = [
        {
            "name": t.name,
            "description": t.description,
            "input_schema": t.input_schema,
        }
        for t in tools
    ]
    return {"tools": visible_tools, "count": len(visible_tools)}

@router.get("/prompt")
async def get_agent_prompt_endpoint(current_user: User = Depends(get_current_user)):
    """Get the agent system prompt and instructions."""
    return {
        "prompt": get_agent_prompt(),
        "context": {
            "user_email": current_user.email,
            "user_roles": [r.name for r in current_user.roles]
        }
    }


@router.post("/user-context/warm", status_code=202)
async def warm_user_context_endpoint(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """Pre-build the caller's context so their first message doesn't wait for it.

    Called on app boot and when a chat surface mounts. The response is only a
    freshness signal — the *point* is the background rebuild it schedules, which
    is why this returns 202 immediately instead of waiting for the (slow)
    identity-provider lookup. Failures are reported, never raised: warming is an
    optimization and must not break page load.
    """
    try:
        return await warm_user_context(db, current_user)
    except Exception as e:  # noqa: BLE001 - warming must never break the client
        logger.warning("Could not warm user context for %s: %s", current_user.email, e)
        return {"enabled": True, "state": "error", "stale": True, "refreshed_at": None}


@router.get("/user-context")
async def get_user_context_endpoint(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """The caller's assembled context plus freshness metadata.

    Scoped to the caller by construction — there is no way to ask for someone
    else's profile. Useful for debugging what the agent was told, and for showing
    a user what the assistant knows about them.
    """
    if not is_feature_enabled("user_context"):
        raise HTTPException(status_code=404, detail="User context is not enabled")
    payload = await get_user_context(db, current_user)
    return {**payload, "prompt_block": render_user_context_block(payload)}


# ---------------------------------------------------------------------------
# Chat sessions (server-side transcripts)
#
# Every handler resolves a session through ``chat_sessions``, which filters on
# the owner's email as part of the lookup — a session is never addressable by id
# alone, so there is no path that returns someone else's conversation.
# ---------------------------------------------------------------------------
class ChatSessionUpsert(BaseModel):
    # The client's DisplayMessage[] array, stored verbatim.
    messages: List[Dict[str, Any]] = PydanticField(default_factory=list)
    surface: Optional[str] = None
    title: Optional[str] = None


@router.get("/sessions")
def list_chat_sessions(
    surface: Optional[str] = None,
    limit: int = 20,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """The caller's transcripts, newest first. Metadata only, no message bodies."""
    sessions = chat_sessions.list_sessions(db, current_user.email, surface=surface, limit=limit)
    return {"sessions": [chat_sessions.to_summary(s) for s in sessions], "count": len(sessions)}


@router.get("/sessions/{session_id}")
def get_chat_session(
    session_id: str,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """One of the caller's transcripts, with its messages."""
    session = chat_sessions.get_session(db, current_user.email, session_id)
    if session is None:
        # 404 for both "no such session" and "not yours" — distinguishing them
        # would confirm another user's session exists.
        raise HTTPException(status_code=404, detail="Chat session not found")
    return chat_sessions.to_detail(session)


@router.put("/sessions/{session_id}")
def put_chat_session(
    session_id: str,
    payload: ChatSessionUpsert,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """Create or replace one of the caller's transcripts."""
    session = chat_sessions.upsert_session(
        db,
        current_user.email,
        session_id,
        messages=payload.messages,
        surface=payload.surface,
        title=payload.title,
    )
    return chat_sessions.to_summary(session)


class ChatSessionRename(BaseModel):
    title: str = PydanticField(..., min_length=1, max_length=200)


@router.patch("/sessions/{session_id}")
def rename_chat_session(
    session_id: str,
    payload: ChatSessionRename,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """Rename one of the caller's transcripts without touching its messages or order."""
    session = chat_sessions.rename_session(db, current_user.email, session_id, payload.title)
    if session is None:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return chat_sessions.to_summary(session)


@router.delete("/sessions/{session_id}")
def delete_chat_session(
    session_id: str,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete one of the caller's transcripts."""
    if not chat_sessions.delete_session(db, current_user.email, session_id):
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"deleted": 1}


@router.delete("/sessions")
def delete_chat_sessions(
    surface: Optional[str] = None,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
):
    """Clear the caller's transcripts, optionally just one surface's."""
    return {"deleted": chat_sessions.delete_sessions(db, current_user.email, surface=surface)}

async def _resolve_user_context_block(db: Session, current_user: User) -> Optional[str]:
    """Render the cached user-context block, or nothing at all.

    Deliberately swallows every failure: this is an enrichment, and a broken
    identity provider or an empty profile must degrade to the old behavior
    (an agent that asks more questions) rather than break the conversation.
    """
    if not is_feature_enabled("user_context"):
        return None
    try:
        payload = await get_user_context(db, current_user)
        return render_user_context_block(payload)
    except Exception as e:  # noqa: BLE001 - never fail a turn over prompt enrichment
        logger.warning("Could not build user context for %s: %s", current_user.email, e)
        return None


async def _build_runner_and_history(
    request: ConversationRequest,
    current_user: User,
    db: Session,
) -> tuple[AgentRunner, List[Dict[str, Any]], str]:
    """Shared setup for both the streaming and non-streaming endpoints.

    Returns ``(runner, history, agent_mode)``. Raises ``HTTPException``
    if the agent feature is disabled.
    """
    if not settings.AGENT_ENABLED:
        raise HTTPException(status_code=503, detail="Agent is currently disabled")

    # Summarize rather than dump: ``editor_draft`` carries a whole workflow draft
    # (instructions markdown + graph), which would flood the log on every turn.
    _ctx = request.context or {}
    _loggable_ctx = {
        k: (f"<{len(v)} keys>" if isinstance(v, dict) else v)
        for k, v in _ctx.items()
    }
    # User and roles are on every line of the request; the turn summary follows at the end.
    logger.info("Incoming agent request context: %s", _loggable_ctx)

    # Two chat surfaces, gated dynamically by the Tool Registry. The unified
    # self-service ("EDH") chat and the workflow-authoring studio each expose a
    # distinct, admin-controlled toolset so e.g. ``run_sql`` never appears
    # while authoring and ``preview_workflow_spec`` never appears in EDH. Authoring
    # mode is requested by the in-page assistant via ``context.mode: "authoring"``.
    requested_mode = ((request.context or {}).get("mode") or "").strip().lower()
    is_authoring = requested_mode == "authoring"
    agent_mode = "authoring" if is_authoring else "unified"
    surface = "workflow" if is_authoring else "edh"

    # The authoring studio sends the workflow the admin has open — including edits
    # they typed but have not saved — so the agent edits what is on screen instead
    # of the (stale) database copy and can't silently revert their wording. Popped
    # from the context dict because the runner dumps remaining context entries into
    # the prompt verbatim as "key: value" lines, which would render this as an
    # unreadable dict repr on top of the formatted block we build here.
    surface_context_block: Optional[str] = None
    if is_authoring and isinstance(request.context, dict):
        from app.agents.prompts import (
            render_editor_draft_block,
            render_studio_list_block,
        )

        # Popped so the runner does not dump these as raw "key: {dict}" lines.
        editor_draft = request.context.pop("editor_draft", None)
        request.context.pop("studio_view", None)
        studio_workflows = request.context.pop("studio_workflows", None)
        parts: List[str] = []
        if editor_draft:
            block = render_editor_draft_block(editor_draft)
            if block:
                parts.append(block)
        elif studio_workflows is not None:
            block = render_studio_list_block(studio_workflows)
            if block:
                parts.append(block)
        surface_context_block = "\n".join(parts) or None
    elif isinstance(request.context, dict) and "page_context" in request.context:
        from app.agents.prompts import render_page_context_block

        # Popped for the same reason as the studio's draft: rendered as a block instead.
        surface_context_block = render_page_context_block(request.context.pop("page_context")) or None

    visible_tools = _resolve_visible_tools(db, current_user, surface)

    user_identity = {
        "email": current_user.email,
        # The display name was resolved by auth but never reached the agent, so
        # it had to ask the user their own name.
        "name": current_user.full_name,
        "roles": ", ".join(current_user.roles),
        "entitlements": ", ".join(current_user.entitlements),
    }

    # Everything the agent already knows about this user (roles, open requests,
    # approvals waiting on them, group memberships), so it stops asking. Served
    # from cache and refreshed in the background, so this never blocks the turn.
    user_context_block = await _resolve_user_context_block(db, current_user)

    runner = AgentRunner(
        tools=visible_tools,
        user_identity=user_identity,
        # A design turn chains far more tool calls than a runtime turn, so the
        # studio gets its own budget — on the shared cap it ran out mid-design.
        max_iterations=(
            settings.AGENT_AUTHORING_MAX_ITERATIONS
            if is_authoring
            else settings.AGENT_MAX_ITERATIONS
        ),
        mode=agent_mode,
        user_context_block=user_context_block,
        surface_context_block=surface_context_block,
        session_id=request.session_id,
    )

    history = _resolve_history(request, current_user, db)

    return runner, history, agent_mode


def _resolve_history(
    request: ConversationRequest,
    current_user: User,
    db: Session,
) -> List[Dict[str, Any]]:
    """Build the model's message history for this turn.

    The client-replayed ``conversation_history`` takes precedence: it is still the
    source of truth while the frontend adopts server-side sessions, so the two
    sides can ship independently. A request carrying only ``session_id`` falls
    back to the stored transcript.
    """
    if not request.conversation_history and request.session_id:
        try:
            session = chat_sessions.get_session(db, current_user.email, request.session_id)
            if session is None:
                # Unknown id, or someone else's — either way this user has no
                # such history. Start clean rather than leaking its existence.
                return []
            return chat_sessions.transcript_to_history(session.messages or [])
        except Exception as e:  # noqa: BLE001 - a bad transcript must not kill the turn
            logger.warning("Could not load session %s history: %s", request.session_id, e)
            return []

    history: List[Dict[str, Any]] = []
    if request.conversation_history:
        for msg in request.conversation_history:
            if msg.type == "tool":
                # Synthetic tool-result replay (e.g. after a Genie poll
                # completes). Preserve linkage to the originating
                # assistant tool_call so the LLM accepts the message.
                history.append(
                    {
                        "role": "tool",
                        "content": msg.content,
                        "tool_call_id": msg.tool_call_id or msg.id,
                        "name": msg.name or "tool",
                    }
                )
            else:
                role = "user" if msg.type == "user" else "assistant"
                entry: Dict[str, Any] = {
                    "role": role,
                    "content": (
                        with_suggestions_block(msg.content, msg.suggestions)
                        if msg.type == "agent"
                        else msg.content
                    ),
                    "timestamp": msg.timestamp,
                    "type": msg.type,
                }
                # When the UI replays an assistant tool-call announcement,
                # carry the ``tool_calls`` block through verbatim so the
                # subsequent ``role='tool'`` message has its required
                # linkage (model serving endpoints reject orphan tool
                # messages with ``HTTP 400 BAD_REQUEST``).
                if msg.type == "agent" and msg.tool_calls:
                    entry["tool_calls"] = msg.tool_calls
                history.append(entry)

    return history


def _extract_obo_token(req: Request) -> Optional[str]:
    """Pull the forwarded user OBO token off the request, if present."""
    if hasattr(req, "state") and hasattr(req.state, "token"):
        token = req.state.token
        if token:
            logger.info(
                f"Agent Endpoint: Found OBO token in request state (len={len(token)})"
            )
            return token
        logger.info("Agent Endpoint: No OBO token in request state")
    return None


@router.post("/conversation", response_model=AgentResponse)
async def handle_conversation(
    request: ConversationRequest, 
    req: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user)
):
    """Handle a conversation turn with the agent."""
    try:
        obo_token = _extract_obo_token(req)
        runner, history, _agent_mode = await _build_runner_and_history(request, current_user, db)

        # Run agent
        result = await runner.run(
            query=request.query,
            history=history,
            context=request.context,
            obo_token=obo_token
        )
        
        agent_message = result.get("content") or ""
        tool_calls = result.get("tool_calls", [])
        
        # Post-processing: Extract JSON instructions
        json_instructions = _extract_json_instructions(agent_message)
        if json_instructions:
            agent_message = _clean_message_remove_json(agent_message)
            if not agent_message.strip():
                agent_message = "Perfect! I have all the information I need. Ready to proceed to the form."

        # Routing and Follow-ups
        form_route = None
        follow_up_questions = None
        requires_more_info = True
        
        if json_instructions:
            form_path = json_instructions.get("form_path", "")
            if form_path:
                path_parts = form_path.strip("/").split("/")
                title = " ".join([part.replace("-", " ").title() for part in path_parts])
                form_route = {"path": form_path, "title": title}
                requires_more_info = False
        
        return AgentResponse(
            message=agent_message,
            follow_up_questions=follow_up_questions,
            form_route=form_route,
            requires_more_info=requires_more_info,
            suggestions=result.get("suggestions") or None,
            confirmation=result.get("confirmation") or None,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in agent conversation: {str(e)}", exc_info=True)
        # Don't expose usage internal errors to the client
        raise HTTPException(status_code=500, detail="An internal error occurred while processing your request.")


@router.post("/conversation/stream")
async def stream_conversation(
    request: ConversationRequest,
    req: Request,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Stream a conversation turn as Server-Sent Events.

    The response media type is ``text/event-stream``; the body is a
    sequence of frames defined by :mod:`app.agents.events`. The browser
    consumes this via fetch + ``ReadableStream`` (see
    ``src/lib/agentStream.ts``) rather than the built-in ``EventSource``,
    since we need POST + custom auth headers.

    Errors during setup raise plain HTTP responses; errors *during*
    streaming are surfaced as ``error`` events so the UI can render
    them in-line without dropping the response.
    """
    obo_token = _extract_obo_token(req)

    try:
        runner, history, _agent_mode = await _build_runner_and_history(request, current_user, db)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error preparing agent stream: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while preparing the agent stream.",
        )

    is_disconnected = getattr(req, "is_disconnected", None)

    async def event_source() -> AsyncIterator[bytes]:
        events = runner.run_stream(
            query=request.query,
            history=history,
            context=request.context,
            obo_token=obo_token,
        )
        try:
            async for event in events:
                # The user pressed Stop (or left): don't spend more model and
                # tool calls on a turn nobody will read.
                if is_disconnected is not None and await is_disconnected():
                    logger.info("Agent stream client disconnected; stopping the turn")
                    break
                # The Self Service agent occasionally embeds a JSON
                # ``route_to_form`` instruction inside its final
                # ``MessageEvent``. We do the same post-processing the
                # non-streaming endpoint does (extract + clean) and
                # emit a structured ``RouteEvent`` so the UI can render
                # the "Continue to form" CTA without parsing markdown.
                if isinstance(event, MessageEvent) and event.content:
                    instructions = _extract_json_instructions(event.content)
                    if instructions:
                        cleaned = _clean_message_remove_json(event.content)
                        if not cleaned.strip():
                            cleaned = (
                                "Perfect! I have all the information I need. "
                                "Ready to proceed to the form."
                            )
                        form_path = instructions.get("form_path", "")
                        if form_path:
                            path_parts = form_path.strip("/").split("/")
                            title = " ".join(
                                part.replace("-", " ").title()
                                for part in path_parts
                            )
                            yield serialize_sse(
                                RouteEvent(path=form_path, title=title)
                            ).encode("utf-8")
                        # Replace the original message with the cleaned
                        # one so the user never sees the raw JSON block.
                        event = event.model_copy(update={"content": cleaned})
                yield serialize_sse(event).encode("utf-8")
        except Exception as e:
            logger.error(f"Agent stream failed mid-flight: {e}", exc_info=True)
            yield serialize_sse(
                ErrorEvent(message="Agent stream failed.", fatal=True)
            ).encode("utf-8")
            yield serialize_sse(DoneEvent()).encode("utf-8")
        finally:
            await events.aclose()

    headers = {
        # Disable buffering on intermediaries (nginx etc.) so events
        # arrive promptly rather than being held until the response
        # body is complete.
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    return StreamingResponse(event_source(), media_type="text/event-stream", headers=headers)

# ---------------------------------------------------------------------------
# Onboarding suggestions (pre-prompting)
# ---------------------------------------------------------------------------

_SUGGESTIONS_LIMIT = 4


class SuggestionItem(BaseModel):
    label: str
    prompt: str


class SuggestionsRequest(BaseModel):
    # Lightweight, client-supplied personalization hints (e.g. the user's most
    # recent chat topics pulled from localStorage). Never trusted for auth.
    recent_topics: Optional[List[str]] = None


class SuggestionsResponse(BaseModel):
    suggestions: List[SuggestionItem]
    # True when generated by the LLM; False when the deterministic fallback ran.
    generated: bool


def _derive_persona(roles: Optional[List[str]]) -> str:
    """Map application roles to a single persona, mirroring the frontend's
    ``derivePersona`` priority order.

    The priority list lives in ``user_context`` because the agent's user-context
    block reports the same persona; keeping one copy stops the two from drifting.
    """
    return derive_persona(roles)


def _parse_suggestions(content: Optional[str], limit: int) -> List[Dict[str, str]]:
    """Extract a JSON array of ``{label, prompt}`` from the LLM response.

    Defensive: tolerates markdown fences and leading/trailing prose, and
    returns ``[]`` for anything unparseable so the caller can fall back.
    """
    if not content:
        return []
    text = content.strip()
    # Pull out the first JSON array we can find.
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end < start:
        return []
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []

    out: List[Dict[str, str]] = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        prompt = str(item.get("prompt", "")).strip()
        if not prompt or prompt.lower() in seen:
            continue
        label = str(item.get("label", "")).strip() or "Suggestion"
        seen.add(prompt.lower())
        out.append({"label": label, "prompt": prompt})
    return out[:limit]


@router.post("/suggestions", response_model=SuggestionsResponse)
async def get_onboarding_suggestions(
    request: SuggestionsRequest,
    current_user: User = Depends(get_current_user),
) -> SuggestionsResponse:
    """Return a short set of personalized starting prompts for the home page.

    One cheap, tool-less LLM call per invocation (the frontend caches the
    result per session). Falls back to deterministic, role-based prompts if the
    model is unavailable or returns anything we can't parse.
    """
    if not is_feature_enabled("onboarding_suggestions"):
        raise HTTPException(status_code=404, detail="Onboarding suggestions are not enabled")

    persona = _derive_persona(current_user.roles)

    try:
        messages = get_onboarding_suggestions_messages(
            persona=persona,
            roles=current_user.roles,
            recent_topics=request.recent_topics,
            limit=_SUGGESTIONS_LIMIT,
        )
        client = AgentLLMClient()
        result = await client.generate_response(
            messages=messages,
            temperature=0.4,
            max_tokens=500,
        )
        parsed = _parse_suggestions(result.get("content", ""), _SUGGESTIONS_LIMIT)
        if parsed:
            return SuggestionsResponse(
                suggestions=[SuggestionItem(**s) for s in parsed],
                generated=True,
            )
        logger.info("Onboarding suggestions: no parseable LLM output, using fallback")
    except Exception as e:  # noqa: BLE001 - never block login on suggestions
        logger.warning(f"Onboarding suggestions LLM call failed, using fallback: {e}")

    fallback = default_onboarding_suggestions(persona, limit=_SUGGESTIONS_LIMIT)
    return SuggestionsResponse(
        suggestions=[SuggestionItem(**s) for s in fallback],
        generated=False,
    )


class FeedbackRequest(BaseModel):
    # trace_id returned on the terminal SSE ``done`` event for the turn.
    trace_id: str
    # Thumbs up/down or a numeric rating; free-form value the judge correlates.
    value: Any
    comment: Optional[str] = None


@router.post("/feedback")
def submit_agent_feedback(
    request: FeedbackRequest,
    current_user: User = Depends(get_current_user),
):
    """Attach user feedback to an agent turn's MLflow trace (best practice).

    Feedback keyed by ``trace_id`` powers the quality dashboard and the
    scheduled LLM-as-judge comparison (human vs. judge agreement).
    """
    from app.agents.tracing import log_feedback, tracing_active

    if not tracing_active():
        # Tracing off: accept but no-op so the UI doesn't error.
        logger.info(
            "Feedback received but tracing disabled (trace=%s value=%s)",
            request.trace_id, request.value,
        )
        return {"recorded": False, "reason": "tracing_disabled"}

    recorded = log_feedback(
        trace_id=request.trace_id,
        value=request.value,
        comment=request.comment,
        user=current_user.email,
    )
    return {"recorded": recorded}


@router.get("/health")
async def agent_health():
    """Health check for agent endpoint."""
    return {"status": "healthy", "agent_enabled": settings.AGENT_ENABLED}
