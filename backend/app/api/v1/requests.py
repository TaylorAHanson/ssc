"""
Request API endpoints.
"""
from fastapi import APIRouter, HTTPException, Depends, status, Request as FastAPIRequest
import fastapi
from fastapi.responses import JSONResponse, Response
import orjson
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session
from app.models.request import Request, RequestCreate, RequestUpdate, StateMachineState, RequestStatus, RequestType
from app.services.request_service import RequestService
from app.db.session import get_db
from app.db import ApprovalModel, RequestModel, EventModel
from app.state_machines.facts import add_fact
from app.workflows.render import render_state, _resolve_spec_dict
from sqlalchemy.orm import selectinload
from datetime import datetime, timezone
import json
import logging

from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.core.config import settings
from app.models.user import User
from app.services import approval_scope
from app.services.state_summary import summarize_state_context
from app.services.request_checkout import visible_conversation

logger = logging.getLogger(__name__)

router = APIRouter()


def _orjson_response(data: Any) -> Response:
    """A JSON response encoded with orjson inside the (sync, threadpool) handler.

    Serializing a large payload (e.g. a Sentinel run's full findings) this way
    keeps the encode off the event loop and releases the GIL. Returning a bare
    Pydantic model instead would make FastAPI re-serialize on the loop — the very
    stall we're avoiding. This replaces the now-deprecated ``ORJSONResponse``
    class while preserving that off-loop behavior.
    """
    return Response(content=orjson.dumps(data), media_type="application/json")


def _summary_metadata(req: RequestModel) -> Dict[str, Any]:
    """The compact list-view metadata for a request.

    Prefers the persisted ``state_summary`` column (so the huge ``state_context``
    is never loaded for the list). Falls back to summarizing ``state_context`` for
    rows written before the column existed / were backfilled — rare, and the
    startup backfill covers existing Sentinel runs.
    """
    if req.state_summary is not None:
        return req.state_summary
    return summarize_state_context(req.state_context)


def _format_request(
    req: RequestModel, db: Session, facts=None, spec_dict=None, summary: bool = False
) -> Optional[Request]:
    """Format a RequestModel into a Request Pydantic model.

    The request ``type`` is a free, data-driven string (it names a workflow in
    the registry), so we never coerce it through an enum — unknown/custom types
    are rendered like any other instead of being silently dropped.

    ``facts``/``spec_dict`` are optional pre-fetched inputs supplied by the
    list endpoints (see :func:`_format_requests_bulk`) to avoid per-request
    fact + spec queries.

    ``summary`` trims the response for list views: ``metadata`` comes from the
    compact ``state_summary`` column (see :func:`_summary_metadata`) instead of
    the huge ``state_context``, and the ``conversation`` transcript is omitted.
    Row-level counts are preserved; the full record is available via
    ``GET /requests/{id}``.
    """
    r_type = req.type

    try:
        sm_state = render_state(req, db, facts=facts, spec_dict=spec_dict)
    except Exception as e:
        logger.error(f"ERROR rendering V2 state for {req.id}: {e}", exc_info=True)
        sm_state = StateMachineState(
            currentState=req.current_state or "unknown",
            states=[],
            currentProgress=None
        )

    try:
        request_status = RequestStatus(req.status)
    except ValueError:
        request_status = RequestStatus.PENDING
        
    approvals = []
    if hasattr(req, "approvals") and req.approvals:
        from app.models.request import Approval
        approver_labels: dict = {}
        if not summary:  # the label reads state_context, which list views never load
            from app.api.v1.approvals import _load_approver_labels
            try:
                approver_labels = _load_approver_labels(db, [(a, req) for a in req.approvals])
            except Exception as e:  # noqa: BLE001 - a missing label falls back to the role
                logger.warning("Couldn't label approvers for request %s: %s", req.id, e)
        for app in req.approvals:
            approvals.append(Approval(
                id=app.id,
                requestId=app.request_id,
                requestTitle=req.title,
                requestType=r_type,
                approvalType=app.approval_type,
                requestedBy=app.requested_by or "",
                requestedByEmail=app.requested_by_email or "",
                assignedToEmail=app.assigned_to_email,
                assignedToRole=app.assigned_to_role,
                approverLabel=approver_labels.get(app.id),
                approvedBy=app.approved_by,
                approvedAt=app.approved_at,
                rejectedBy=app.rejected_by,
                rejectedAt=app.rejected_at,
                status=app.status,
                createdAt=app.created_at,
                updatedAt=app.updated_at,
                rejectionNote=app.rejection_note,
                delegatedTo=app.delegated_to,
                delegatedToEmail=app.delegated_to_email,
                supersededNote=app.superseded_note,
                breakGlass=bool(app.break_glass),
            ))

    return Request(
        id=req.id,
        type=r_type,
        title=req.title,
        status=request_status,
        createdAt=req.created_at,
        updatedAt=req.updated_at,
        stateMachine=sm_state,
        requiresTraining=req.requires_training,
        trainingCompleted=req.training_completed,
        environment=req.environment,
        requester_email=req.requester_email,
        lastError=req.last_error,
        metadata=_summary_metadata(req) if summary else (req.state_context or {}),
        conversation=None if summary else visible_conversation(req),
        requestSummary=None if summary else req.request_summary,
        approvals=approvals
    )

def _format_requests_bulk(
    requests: List[RequestModel], db: Session, summary: bool = False
) -> List[Request]:
    """Format a page of requests with O(1) fact + spec queries (no N+1).

    A naive loop over ``_format_request`` issues, per request, a fact query, a
    published-graph-spec query, and a lazy approvals load — i.e. ~3N+1 queries
    for a page of N. Here we instead:
      * batch every page request's facts in a single ``IN (...)`` query,
      * resolve the graph spec once per distinct request *type* (it's keyed only
        on type), and
      * rely on the caller eager-loading ``approvals`` via ``selectinload``.
    """
    if not requests:
        return []

    req_ids = [r.id for r in requests]
    facts_by_req: dict = {}
    all_facts = (
        db.query(EventModel)
        .filter(EventModel.request_id.in_(req_ids))
        .order_by(EventModel.created_at.asc())
        .all()
    )
    for f in all_facts:
        facts_by_req.setdefault(f.request_id, []).append(f)

    spec_cache: dict = {}
    out: List[Request] = []
    for req in requests:
        if req.type not in spec_cache:
            spec_cache[req.type] = _resolve_spec_dict(req, db)
        formatted = _format_request(
            req, db, facts=facts_by_req.get(req.id, []), spec_dict=spec_cache[req.type],
            summary=summary,
        )
        if formatted:
            out.append(formatted)
    return out


@router.get("", response_model=List[Request])
def get_requests(
    skip: int = 0,
    limit: int = 100,
    mine: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get all requests.

    ``mine=true`` limits someone who can see every request to their own too, so the
    "My requests" list isn't crowded out by everyone else's (e.g. automated runs).

    Defined as a *sync* handler so Starlette runs it in the worker threadpool:
    formatting + JSON encoding a large page (e.g. a Sentinel run with tens of
    thousands of violations) is CPU-bound and would otherwise block the single
    event loop, starving every other in-flight request. We also serialize with
    orjson here (fast, releases the GIL) and return the ready Response so FastAPI
    doesn't re-encode it back on the loop.
    """
    # Build query; eager-load approvals to avoid a per-request lazy load.
    query = db.query(RequestModel).options(selectinload(RequestModel.approvals))
    
    # Without requests.view_all a caller only sees their own requests
    if mine or not current_user.can("requests.view_all"):
        query = query.filter(RequestModel.requester_email == current_user.email)
    
    requests = query.order_by(RequestModel.created_at.desc()).offset(skip).limit(limit).all()
    formatted = _format_requests_bulk(requests, db)
    return _orjson_response([r.model_dump(mode="json") for r in formatted])


from pydantic import BaseModel as _PydanticBase

class PaginatedRequestsResponse(_PydanticBase):
    items: List[Request]
    total: int

@router.get("/paginated", response_model=PaginatedRequestsResponse)
def get_paginated_requests(
    skip: int = 0,
    limit: int = 10,
    type: Optional[str] = None,
    search: Optional[str] = None,
    summary: bool = False,
    exclude_type: Optional[List[str]] = fastapi.Query(None),
    created_after: Optional[datetime] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get paginated requests with optional filtering and search.

    ``summary=true`` returns list-optimized rows: heavy ``metadata`` arrays (e.g.
    a Sentinel run's full violation records) and the conversation transcript are
    omitted while aggregate counts are preserved — much smaller payloads for a
    growing table. Open a row to fetch its full record via ``GET /requests/{id}``.

    ``exclude_type`` (repeatable) drops request types, so high-volume automated
    runs don't crowd people's requests out of a page; ``created_after`` bounds
    the page to a time window.
    """
    from sqlalchemy import or_
    from sqlalchemy.orm import defer

    query = db.query(RequestModel).options(selectinload(RequestModel.approvals))
    # In summary mode never fetch the (potentially hundreds-of-MB) state_context
    # or conversation columns — the list reads the compact state_summary instead.
    # This is what makes the list fast regardless of run size.
    if summary:
        query = query.options(
            defer(RequestModel.state_context),
            defer(RequestModel.conversation),
            defer(RequestModel.request_summary),
        )

    # OmniGuard viewers list every OmniGuard run (most are scheduled, filed by the app).
    sentinel_list = type == RequestType.ENFORCEMENT_SENTINEL.value and current_user.can("sentinel.view")
    if not (current_user.can("requests.view_all") or sentinel_list):
        query = query.filter(RequestModel.requester_email == current_user.email)
        
    if type:
        query = query.filter(RequestModel.type == type)

    if exclude_type:
        query = query.filter(or_(RequestModel.type.is_(None), RequestModel.type.notin_(exclude_type)))

    if created_after:
        # Timestamps are stored as naive UTC.
        if created_after.tzinfo is not None:
            created_after = created_after.astimezone(timezone.utc).replace(tzinfo=None)
        query = query.filter(RequestModel.created_at >= created_after)
        
    if search:
        search_term = f"%{search}%"
        # Search title, status, environment, ID, and the metadata JSON. In summary
        # mode search the compact state_summary column, NOT state_context: casting
        # the big blob to text would detoast every row (defeating the whole point).
        from sqlalchemy import cast, String

        meta_col = RequestModel.state_summary if summary else RequestModel.state_context
        query = query.filter(
            or_(
                RequestModel.title.ilike(search_term),
                RequestModel.status.ilike(search_term),
                RequestModel.environment.ilike(search_term),
                RequestModel.id.ilike(search_term),
                cast(meta_col, String).ilike(search_term)
            )
        )
        
    # Get total count before pagination
    total = query.count()
    
    # Order by newest first
    requests = query.order_by(RequestModel.created_at.desc()).offset(skip).limit(limit).all()
    response_list = _format_requests_bulk(requests, db, summary=summary)
    payload = PaginatedRequestsResponse(items=response_list, total=total)
    # Sync handler + orjson => formatting/encoding happen in the threadpool, off
    # the event loop (see get_requests). Return the ready Response so FastAPI
    # doesn't re-serialize on the loop.
    return _orjson_response(payload.model_dump(mode="json"))


def _can_view_request(current_user: User, request: RequestModel) -> bool:
    """The requester, anyone who sees every request, and OmniGuard viewers for OmniGuard runs."""
    if request.requester_email == current_user.email or current_user.can("requests.view_all"):
        return True
    return request.type == RequestType.ENFORCEMENT_SENTINEL.value and current_user.can("sentinel.view")


@router.get("/{request_id}", response_model=Request)
def get_request(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get a specific request by ID.

    Sync handler on purpose: a single request can carry a very large
    ``state_context`` (e.g. a Sentinel run with tens of thousands of violation
    records). Formatting + JSON-encoding that on the event loop would freeze the
    whole app (other tabs, the context catalog, etc.) until it finished. Running
    in the threadpool and encoding with orjson (which releases the GIL) keeps the
    app responsive while the big payload is built.
    """
    from app.db.session import get_database_url
    db_url = get_database_url()
    logger.info(f"[GET /requests/{request_id}] Using database: {db_url[:50]}...")
    
    request_model = RequestService.get_request(db, request_id)
    if not request_model:
        # Debug: List all request IDs to see what's in the DB
        all_requests = db.query(RequestModel).limit(10).all()
        logger.error(f"[GET /requests/{request_id}] ❌ NOT FOUND. Existing requests: {[r.id for r in all_requests]}")
        raise HTTPException(status_code=404, detail="Request not found")
    
    logger.info(f"[GET /requests/{request_id}] ✅ Found request")
        
    # Check permission
    if not _can_view_request(current_user, request_model):
        logger.warning(f"Unauthorized access attempt to {request_id} by {current_user.email}")
        raise HTTPException(status_code=403, detail="Not authorized to view this request")
        
    formatted = _format_request(request_model, db)
    if not formatted:
        raise HTTPException(status_code=500, detail="Failed to format request")

    # Sentinel runs keep only counts/summary in state_context; the full per-record
    # detail (all violations + checks) lives in the joined ``sentinel_findings``
    # table. Rehydrate it here so the detail view has the complete set to search /
    # scroll. This is the on-demand detail path (already off the event loop +
    # orjson), so building the big payload here doesn't stall the app.
    if request_model.type == "enforcement_sentinel":
        from app.services.sentinel_findings import (
            has_findings, load_run_checks, load_run_violations,
        )

        if has_findings(db, request_id):
            meta = dict(formatted.metadata or {})
            meta["violations"] = load_run_violations(db, request_model)
            meta["checks"] = load_run_checks(db, request_model)
            formatted.metadata = meta

    return _orjson_response(formatted.model_dump(mode="json"))


@router.get("/{request_id}/status")
def get_request_status(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get just the status of a request."""
    request = RequestService.get_request(db, request_id)
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    if not _can_view_request(current_user, request):
        raise HTTPException(status_code=403, detail="Not authorized to view this request")

    return {
        "status": request.status,
        "current_state": request.current_state,
        "updated_at": request.updated_at
    }


@router.get("/{request_id}/graph")
def get_request_graph(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The authored workflow graph for this request plus live per-node status.

    Powers the request-detail visual runner: the same graph_spec the no-code
    editor draws, annotated with which nodes are done / current / pending /
    rejected (derived from the fact log + status).
    """
    request = RequestService.get_request(db, request_id)
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    if not _can_view_request(current_user, request):
        raise HTTPException(status_code=403, detail="Not authorized to view this request")

    from app.workflows.render import live_graph
    return live_graph(request, db)


@router.post("", response_model=dict, status_code=status.HTTP_201_CREATED)
def create_request(
    request_data: RequestCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Create a new request."""
    # Admin-only workflow types must be gated server-side, not just by hiding
    # the UI. The enforcement sentinel scans/remediates governed assets, so a
    # crafted API call shouldn't be able to start one without the right role.
    if request_data.type == RequestType.ENFORCEMENT_SENTINEL.value and not current_user.can(
        "governance.control_tower"
    ):
        raise HTTPException(status_code=403, detail="Not authorized to start enforcement sentinel runs")

    # Set the requester email from authenticated user
    request_data.requester_email = current_user.email
    
    # Inject user context into metadata if missing
    if not request_data.metadata:
        request_data.metadata = {}
        
    if "requested_by" not in request_data.metadata:
        request_data.metadata["requested_by"] = current_user.full_name or current_user.email
        
    if "requested_by_email" not in request_data.metadata:
        request_data.metadata["requested_by_email"] = current_user.email
            
    request_obj = RequestService.create_request(db, request_data)
    return {
        "request_id": request_obj.id,
        "status": request_obj.status,
        "message": "Request created successfully"
    }


def _claim_pending_approval(db: Session, approval: ApprovalModel, fields: Dict[str, Any]) -> None:
    """Apply ``fields`` to ``approval`` only if it is still pending (compare-and-set).

    Two concurrent approve/reject calls (a double-click, approve racing reject, or
    two replicas) can both read the same pending approval. Only the first may act
    on it; the second gets a 409 instead of recording a duplicate or
    contradictory fact.
    """
    claimed = (
        db.query(ApprovalModel)
        .filter(ApprovalModel.id == approval.id, ApprovalModel.status == "pending")
        .update(fields)
    )
    if not claimed:
        raise HTTPException(status_code=409, detail="This approval has already been acted on")


def approval_authority_for(approval: ApprovalModel, current_user: User) -> Optional[str]:
    """``approval_scope.DESIGNATED``, ``BREAK_GLASS`` or None for this user and approval."""
    return approval_scope.approval_authority(
        approval,
        email=current_user.email,
        roles=current_user.roles,
        entitlements=current_user.entitlements,
    )


def _authorize_approval_actor(approval: ApprovalModel, current_user: User) -> str:
    """Enforce that the caller is a designated approver, or a Super Admin using break-glass.

    Returns how they may act (``approval_scope.DESIGNATED`` or ``BREAK_GLASS``).

    The designated approvers are whoever the gate addressed the approval to: a person
    (``assigned_to_email``: an owner, a configured approver) or a group or role
    (``assigned_to_role``: an approver group, a UC owner group, an app role), matched
    case-insensitively against the caller's own roles and Databricks groups, as the
    inbox's visibility filter does. An approval addressed to nobody goes to the role
    that owns its type: Application Admins for an Application Admin step or a manual
    task. Admin roles aren't approvers otherwise: an Application Admin can't act on an
    Application Admin step that names an approver group, and Super Admin doesn't stand
    in for any role. A Super Admin acts on an approval addressed to someone else only
    while ``APPROVALS_SUPER_ADMIN_BREAK_GLASS`` is on, and the decision is then marked
    break-glass on the approval and its fact (``_record_break_glass``).
    """
    authority = approval_authority_for(approval, current_user)
    if authority:
        return authority

    if not approval_scope.has_assignee(approval) and (
        approval.approval_type not in approval_scope.DEFAULT_APPROVER_CAPABILITY
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                f"This {approval.approval_type} approval names no approver, so nobody is designated "
                "to act on it. Give the workflow's step an approver, or a Super Admin can act on it "
                "while break-glass approvals are turned on in Settings."
            ),
        )

    raise HTTPException(
        status_code=403,
        detail=(
            f"Only the assigned {approval.approval_type} approver "
            f"({approval_scope.designated_label(approval)}) "
            "can act on this request."
        ),
    )


def _pick_approval(pending_approvals: List[ApprovalModel], current_user: User,
                   refusals: Optional[List[str]] = None):
    """The first pending approval the caller may act on, preferring one they're designated for.

    Returns ``(approval, authority)``, or ``(None, None)``. Why each other approval was
    refused is appended to ``refusals`` when given (for the "not an approver" log line).
    """
    fallback = None
    for pending in pending_approvals:
        try:
            authority = _authorize_approval_actor(pending, current_user)
        except HTTPException as exc:
            if refusals is not None:
                refusals.append(f"{pending.approval_type}: {exc.detail}")
            continue
        if authority == approval_scope.DESIGNATED:
            return pending, authority
        if fallback is None:
            fallback = (pending, authority)
    return fallback or (None, None)


def _record_break_glass(db: Session, request_id: str, approval: ApprovalModel, actor: str,
                        decision: str, fact: Dict[str, Any]) -> None:
    """Mark a break-glass decision on its fact, record a separate audit fact and log a warning."""
    designated = approval_scope.designated_label(approval)
    fact["break_glass"] = True
    fact["designated_approver"] = designated
    add_fact(db, request_id, "break_glass_override", {
        "decision": decision,
        "approval_id": approval.id,
        "approval_type": approval.approval_type,
        "designated_approver": designated,
        "decided_by": actor,
    }, actor=actor, commit=False)
    logger.warning(
        "Break-glass %s of a %s approval addressed to %s",
        decision, approval.approval_type, designated,
        extra={"data": {"request_id": request_id, "approval_id": approval.id, "decision": decision,
                        "approval_type": approval.approval_type, "designated_approver": designated}},
    )


SELF_APPROVAL_DETAIL = "You can't approve your own request. Another approver must."
BULK_APPROVE_MAX = 100


def is_own_request(requester_email: Optional[str], current_user: User) -> bool:
    mine = (current_user.email or "").strip().lower()
    return bool(mine) and (requester_email or "").strip().lower() == mine


def self_approval_blocked(requester_email: Optional[str], current_user: User) -> bool:
    """``APPROVALS_DENY_SELF_APPROVAL`` stops the requester approving (not rejecting) their own request."""
    return bool(settings.APPROVALS_DENY_SELF_APPROVAL) and is_own_request(requester_email, current_user)


def _approve(db: Session, request_id: str, current_user: User, comment: Optional[str] = None) -> Dict[str, str]:
    """Approve one request and commit. Raises HTTPException when it can't."""
    # Find all pending approvals for this request
    pending_approvals = (
        db.query(ApprovalModel)
        .filter(
            ApprovalModel.request_id == request_id,
            ApprovalModel.status == "pending",
        )
        .order_by(ApprovalModel.created_at.asc())
        .all()
    )

    if not pending_approvals:
        raise HTTPException(status_code=404, detail="No pending approval found for this request")

    # Segregation of duties, ahead of everything else (break-glass included).
    requester_email = db.query(RequestModel.requester_email).filter(RequestModel.id == request_id).scalar()
    if self_approval_blocked(requester_email, current_user):
        logger.info("Approval refused for %s: self-approval is blocked", request_id,
                    extra={"data": {"actor": current_user.email}})
        raise HTTPException(status_code=403, detail=SELF_APPROVAL_DETAIL)

    refusals: List[str] = []
    approval, authority = _pick_approval(pending_approvals, current_user, refusals)
    if not approval:
        logger.info("Approval refused for %s: not an approver", request_id,
                    extra={"data": {"actor": current_user.email, "roles": list(current_user.roles or []),
                                    "refusals": refusals}})
        raise HTTPException(status_code=403, detail="You are not authorized to approve this request")
    break_glass = authority == approval_scope.BREAK_GLASS

    approved_by = current_user.email

    # Update approval status immediately (only if it is still pending)
    _claim_pending_approval(db, approval, {
        "status": "approved",
        "approved_by": approved_by,
        "approved_at": datetime.now(timezone.utc),
        "break_glass": break_glass,
    })

    fact = {
        "approval_type": approval.approval_type,
        "approved_by": approved_by,
        "approved_at": datetime.now(timezone.utc).isoformat()
    }
    if comment and comment.strip():
        fact["comment"] = comment.strip()
    if break_glass:
        _record_break_glass(db, request_id, approval, approved_by, "approved", fact)
    # Record fact (this is the source of truth)
    add_fact(db, request_id, "approval_received", fact, actor=approved_by)

    db.commit()

    return {"status": "approved", "message": "Approval recorded. State will be updated by poller."}


@router.post("/{request_id}/approve", status_code=status.HTTP_200_OK)
def approve_request(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Approve a request using fact-based approach.

    Records a fact (approval_received) - this is the source of truth.
    The state machine will reconcile state based on facts.

    Authorization: only a designated approver of the current pending approval (e.g.
    the data owner for data_owner_approval, the approver group for an access rule
    change) may approve (``_authorize_approval_actor``). A Super Admin may override
    only while break-glass approvals are on, and the override is recorded. With
    ``APPROVALS_DENY_SELF_APPROVAL`` on, nobody (break-glass included) may approve
    their own request.
    """
    return _approve(db, request_id, current_user)


class BulkApproveIn(BaseModel):
    request_ids: List[str] = Field(min_length=1, max_length=BULK_APPROVE_MAX)
    comment: Optional[str] = Field(default=None, max_length=2000)


class BulkApproveItem(BaseModel):
    request_id: str
    ok: bool
    status_code: int
    detail: str


class BulkApproveOut(BaseModel):
    results: List[BulkApproveItem]


@router.post("/approve-bulk", response_model=BulkApproveOut, status_code=status.HTTP_200_OK)
def approve_requests_bulk(
    body: BulkApproveIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Approve several requests, each exactly as ``POST /{id}/approve`` would.

    Each id commits (or rolls back) on its own, so one failure doesn't affect the
    others; the response reports the outcome per id, in the order given.
    """
    results: List[BulkApproveItem] = []
    for request_id in dict.fromkeys(body.request_ids):
        try:
            out = _approve(db, request_id, current_user, comment=body.comment)
            results.append(BulkApproveItem(request_id=request_id, ok=True, status_code=200, detail=out["message"]))
        except HTTPException as exc:
            db.rollback()
            results.append(BulkApproveItem(
                request_id=request_id, ok=False, status_code=exc.status_code, detail=str(exc.detail),
            ))
        except Exception:  # noqa: BLE001 - report it against this id and carry on
            db.rollback()
            logger.exception("Bulk approve failed for request %s", request_id)
            results.append(BulkApproveItem(
                request_id=request_id, ok=False, status_code=500, detail="The approval couldn't be recorded.",
            ))
    return BulkApproveOut(results=results)


@router.post("/{request_id}/reject", status_code=status.HTTP_200_OK)
def reject_request(
    request_id: str,
    rejection_data: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Reject a request using fact-based approach.
    
    Records a fact (request_rejected) - this is the source of truth.
    The state machine will reconcile state based on facts.
    """
    # Find all pending approvals for this request
    pending_approvals = (
        db.query(ApprovalModel)
        .filter(
            ApprovalModel.request_id == request_id,
            ApprovalModel.status == "pending",
        )
        .order_by(ApprovalModel.created_at.asc())
        .all()
    )

    if not pending_approvals:
        raise HTTPException(status_code=404, detail="No pending approval found for this request")

    approval, authority = _pick_approval(pending_approvals, current_user)
    if not approval:
        raise HTTPException(status_code=403, detail="You are not authorized to reject this request")
    break_glass = authority == approval_scope.BREAK_GLASS

    rejected_by = current_user.email
    rejection_note = rejection_data.get("rejection_note")

    # Update approval status immediately (only if it is still pending)
    _claim_pending_approval(db, approval, {
        "status": "rejected",
        "rejected_by": rejected_by,
        "rejection_note": rejection_note,
        "rejected_at": datetime.now(timezone.utc),
        "break_glass": break_glass,
    })

    fact = {
        "rejected_by": rejected_by,
        "rejection_note": rejection_note,
        "approval_type": approval.approval_type
    }
    if break_glass:
        _record_break_glass(db, request_id, approval, rejected_by, "rejected", fact)
    # Record fact (this is the source of truth)
    add_fact(db, request_id, "request_rejected", fact, actor=rejected_by)
    
    db.commit()
    
    return {"status": "rejected", "message": "Rejection recorded. State will be updated by poller."}


@router.delete("/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_request(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Delete a request."""
    request = db.query(RequestModel).filter(RequestModel.id == request_id).first()
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    
    # Only the owner, or someone who can see every request, can delete
    if not current_user.can("requests.view_all") and request.requester_email != current_user.email:
        raise HTTPException(status_code=403, detail="Not authorized to delete this request")

    from app.services.metadata import requests as metadata_requests

    if request.type == metadata_requests.WORKFLOW_ID:
        # Withdraw the waiting change on the Metadata Manager side; an already-saved change can't be
        # undone by deleting its request, so that delete is refused.
        from app.services.metadata.errors import MetadataError

        try:
            metadata_requests.withdraw(db, request)
        except MetadataError as exc:
            raise HTTPException(status_code=409, detail=exc.message) from None

    # Explicitly clear the run's joined findings. The DB-level FK cascades on
    # Postgres, but SQLite (local dev) doesn't enforce it by default, so do it
    # here to avoid orphaned rows regardless of dialect.
    from app.db.sentinel_finding import SentinelFindingModel

    db.query(SentinelFindingModel).filter(
        SentinelFindingModel.request_id == request_id
    ).delete(synchronize_session=False)
    db.delete(request)
    db.commit()
    return None

@router.post("/{request_id}/complete-training", status_code=status.HTTP_200_OK)
def complete_training(
    request_id: str,
    db: Session = Depends(get_db)
):
    """
    Mark training as complete using fact-based approach.
    
    Records a fact (training_completed) - this is the source of truth.
    The state machine will reconcile state based on facts.
    """
    request = RequestService.get_request(db, request_id)
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
        
    if not request.requires_training:
        raise HTTPException(status_code=400, detail="Request does not require training")
    
    # Record fact (this is the source of truth)
    add_fact(
        db, request_id, "training_completed",
        {},
        actor="user"  # TODO: Get from auth context
    )
    
    db.commit()
    
    return {
        "status": "success",
        "message": "Training completion recorded. State will be updated by poller.",
        "request_id": request.id
    }


from pydantic import BaseModel as _PydanticBase

class EditParametersRequest(_PydanticBase):
    parameters: dict
    note: Optional[str] = None


@router.post("/{request_id}/edit-parameters", status_code=status.HTTP_200_OK)
def edit_parameters(
    request_id: str,
    body: EditParametersRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Edit the workflow input parameters for a request and restart execution.

    This is an ADDITIVE operation — no facts are deleted. Instead:
    1. A `parameters_edited` fact is recorded as an immutable temporal boundary.
    2. The pending approval is marked `superseded` (its history is preserved).
    3. The state_context is updated with the new parameters.
    4. The lock is cleared so the poller picks it up immediately.

    The poller calls tick() → detects `has_parameters_edited=True` → transitions
    through `parameters_updated` → back to `terraform_planning` → fresh plan runs.

    Requires: the requests.edit_parameters capability.
    Only valid when current_state is in the SM's get_editable_states() list.
    """
    from app.workflows.graphs import editable_states as v2_editable_states
    from app.workflows.render import render_state

    if not current_user.can("requests.edit_parameters"):
        raise HTTPException(status_code=403, detail="Only Application Admins can edit workflow parameters")

    request_model = db.query(RequestModel).filter(RequestModel.id == request_id).first()
    if not request_model:
        raise HTTPException(status_code=404, detail="Request not found")

    allowed = v2_editable_states(request_model.type)
    current_state = render_state(request_model, db).currentState
    if current_state not in allowed:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Cannot edit parameters in state '{current_state}'. "
                f"Edit is only allowed in: {allowed}"
            )
        )

    old_params = (request_model.state_context or {}).copy()

    # Never allow editing internal identity fields via this endpoint
    _BLOCKED = {"requested_by", "requested_by_email"}
    sanitized = {k: v for k, v in body.parameters.items() if k not in _BLOCKED}

    # Merge (non-destructive — keys not in payload are preserved)
    updated_context = old_params.copy()
    updated_context.update(sanitized)
    request_model.state_context = updated_context

    # Record the immutable audit fact. This timestamp becomes the temporal boundary
    # that separates prior execution facts from the current run.
    add_fact(
        db, request_id, "parameters_edited",
        {
            "edited_by": current_user.email,
            "note": body.note or "",
            "old_params": {k: v for k, v in old_params.items() if k not in _BLOCKED},
            "new_params": sanitized,
        },
        actor=current_user.email
    )

    # Supersede any pending approvals — generated for old parameters.
    # NOT deleted: the history of what happened is preserved.
    pending_approvals = db.query(ApprovalModel).filter(
        ApprovalModel.request_id == request_id,
        ApprovalModel.status == "pending"
    ).all()

    for pending in pending_approvals:
        logger.info(f"[edit-parameters] Superseding approval {pending.id} for request {request_id}")
        pending.status = "superseded"
        pending.superseded_note = (
            f"Superseded by parameter edit from {current_user.email}: {body.note or '(no note)'}"
        )

    # Release the lock so the poller processes the state transition immediately
    request_model.locked_by = None
    request_model.locked_until = None
    request_model.updated_at = datetime.now(timezone.utc)

    db.commit()

    logger.info(
        f"[edit-parameters] Request {request_id} parameters updated "
        f"by {current_user.email}. Fields: {list(sanitized.keys())}"
    )

    return {
        "status": "parameters_updated",
        "message": (
            "Parameters saved. The pending approval has been superseded. "
            "A new plan will be generated and a fresh approval task created."
        ),
        "request_id": request_id,
        "updated_parameters": list(sanitized.keys()),
    }


class EnforcementActionRequest(_PydanticBase):
    resource_id: str
    resource_type: str
    action: str
    policy_name: str
    reason: Optional[str] = None
    # Host of the workspace the resource lives in (multi-workspace runs). When
    # set, the action is executed against that workspace; otherwise the app's
    # home workspace is used.
    workspace_host: Optional[str] = None


@router.post("/{request_id}/enforcement-action", status_code=status.HTTP_200_OK)
async def execute_enforcement_action(
    request_id: str,
    body: EnforcementActionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Execute a specific enforcement action manually (e.g. from audit mode)."""
    if not current_user.can("governance.control_tower"):
        raise HTTPException(status_code=403, detail="Not authorized to execute enforcement actions")

    from app.providers.databricks.handlers import (
        AppResourceHandler, ClusterResourceHandler, JobResourceHandler,
        SqlWarehouseResourceHandler, DashboardResourceHandler,
        GenieSpaceResourceHandler, ServicePrincipalResourceHandler,
        NotebookResourceHandler, VolumeResourceHandler
    )
    from app.providers.databricks.handlers.dataset_handler import DatasetResourceHandler
    from app.db.enforcement_audit import EnforcementAuditModel
    from app.workflows.sentinel import _new_workspace_client, revalidate_violation
    import uuid

    host = (body.workspace_host or "").strip() or None
    try:
        # Resolve the client for the resource's workspace (multi-workspace runs);
        # falls back to the app's home workspace when no host is provided.
        workspace_client = _new_workspace_client(host)
    except Exception as e:
        logger.error(f"Failed to init databricks client: {e}")
        raise HTTPException(status_code=500, detail="Failed to initialize Databricks client")

    # Resolve the workspace NAME (for the audit row's dedup key) from the host.
    workspace_name: Optional[str] = None
    if host:
        try:
            from app.core.workspaces import get_workspace_config

            cfg = get_workspace_config(host)
            workspace_name = cfg.name if cfg else None
        except Exception:  # noqa: BLE001 - audit tagging is best-effort
            workspace_name = None

    handlers = {
        "app": AppResourceHandler(workspace_client),
        "cluster": ClusterResourceHandler(workspace_client),
        "job": JobResourceHandler(workspace_client),
        "sql_warehouse": SqlWarehouseResourceHandler(workspace_client),
        "dashboard": DashboardResourceHandler(workspace_client),
        "genie_space": GenieSpaceResourceHandler(workspace_client),
        "service_principal": ServicePrincipalResourceHandler(workspace_client),
        "notebook": NotebookResourceHandler(workspace_client),
        "storage": VolumeResourceHandler(workspace_client),
        "table": DatasetResourceHandler(workspace_client),
        "data_product": DatasetResourceHandler(workspace_client),
    }

    handler = handlers.get(body.resource_type)
    if not handler:
        raise HTTPException(status_code=400, detail=f"No handler for resource type: {body.resource_type}")

    action_to_take = body.action.upper()
    executed_action = f"manual_{action_to_take.lower()}"

    if body.resource_type == "app":
        from app.providers.databricks.handlers.app_handler import is_protected_app

        if action_to_take in ("KILL", "STOP_AND_REVOKE", "STOP") and is_protected_app(body.resource_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot execute destructive action on protected app '{body.resource_id}'. This app is protected by platform safety policy.",
            )

    # Before a DESTRUCTIVE action, re-validate that the violation still exists.
    # A user may have already remediated it since the scan; we must not punish
    # them for a stale finding. Safe/reversible actions (certify/uncertify/warn)
    # are not gated. We only proceed on a POSITIVE confirmation that it still
    # violates — "fixed", "gone", or "couldn't determine" all abort.
    if action_to_take in ("KILL", "STOP_AND_REVOKE", "STOP"):
        recheck = await revalidate_violation(
            workspace_client=workspace_client,
            host=host,
            resource_type=body.resource_type,
            resource_id=body.resource_id,
            policy_name=body.policy_name,
        )
        if recheck.get("still_violates") is False:
            logger.info(
                "Aborting manual %s on %s (%s): re-validation shows the violation "
                "is no longer present (%s).",
                action_to_take, body.resource_id, body.policy_name, recheck.get("reason"),
            )
            # Record an audit row so the abort is visible in history.
            try:
                db.add(EnforcementAuditModel(
                    id=str(uuid.uuid4()),
                    request_id=request_id,
                    resource_id=body.resource_id,
                    resource_type=body.resource_type,
                    workspace=workspace_name,
                    policy_name=body.policy_name,
                    severity="MANUAL",
                    intended_action=action_to_take,
                    executed_action="aborted_revalidated",
                    reason=(
                        f"{action_to_take} aborted by {current_user.email}: violation no longer present "
                        f"on re-validation ({recheck.get('detail') or recheck.get('reason')})."
                    ),
                ))
                db.commit()
            except Exception as audit_err:  # noqa: BLE001
                logger.warning(f"Could not record re-validation abort audit: {audit_err}")
                db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "This violation is no longer present — it appears to have already been "
                    "remediated, so the action was not executed. Re-run the scan to refresh."
                ),
            )
        if recheck.get("still_violates") is None:
            # Couldn't confirm (no handler / discovery or evaluation error). Do NOT
            # kill on uncertainty — surface the reason and let the admin retry.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Could not re-validate that this violation still exists, so the destructive "
                    f"action was aborted for safety. {recheck.get('detail') or ''} Please retry."
                ).strip(),
            )

    audit_reason = f"Manually executed by {current_user.email}. Original reason: {body.reason}"
    try:
        if action_to_take in ("KILL", "STOP_AND_REVOKE"):
            if body.resource_type == "app" and hasattr(handler, "stop_and_revoke"):
                stop_res = await handler.stop_and_revoke(body.resource_id)
                if stop_res.get("status") == "skipped_protected":
                    raise HTTPException(status_code=400, detail=stop_res.get("message", "App is protected."))
                import json

                prev_acl = stop_res.get("previous_acl") or []
                executed_action = "manual_stop_and_revoke"
                audit_reason = (
                    f"Manually executed stop_and_revoke by {current_user.email}. "
                    f"Previous ACL snapshot: {json.dumps(prev_acl)}. Original reason: {body.reason}"
                )
            else:
                await handler.kill(body.resource_id)
        elif action_to_take == "STOP":
            # App-only, non-revoking stop (idle apps): stop the app but leave its
            # ACLs intact so the owner can restart it without a reinstate.
            if body.resource_type == "app" and hasattr(handler, "stop"):
                stop_res = await handler.stop(body.resource_id)
                if stop_res.get("status") == "skipped_protected":
                    raise HTTPException(status_code=400, detail=stop_res.get("message", "App is protected."))
                executed_action = "manual_stop"
                audit_reason = (
                    f"Manually stopped (access left intact) by {current_user.email}. "
                    f"Original reason: {body.reason}"
                )
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"STOP is only supported for apps, not '{body.resource_type}'.",
                )
        elif action_to_take == "REINSTATE":
            if hasattr(handler, "reinstate_permissions"):
                import json

                prior_audit = (
                    db.query(EnforcementAuditModel)
                    .filter(
                        EnforcementAuditModel.resource_id == body.resource_id,
                        EnforcementAuditModel.resource_type == body.resource_type,
                        EnforcementAuditModel.executed_action.in_(("automated_stop_and_revoke", "manual_stop_and_revoke")),
                    )
                    .order_by(EnforcementAuditModel.created_at.desc())
                    .first()
                )
                prev_acl = None
                if prior_audit and "Previous ACL snapshot:" in (prior_audit.reason or ""):
                    try:
                        raw = prior_audit.reason.split("Previous ACL snapshot:", 1)[1].strip()
                        start_idx = raw.find("[")
                        end_idx = raw.rfind("]")
                        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                            prev_acl = json.loads(raw[start_idx : end_idx + 1])
                        else:
                            prev_acl = json.loads(raw)
                    except Exception as parse_err:
                        logger.warning("Could not parse previous ACL snapshot: %s", parse_err)
                success = await handler.reinstate_permissions(body.resource_id, original_acl=prev_acl)
                if not success:
                    raise HTTPException(status_code=500, detail=f"Failed to reinstate permissions on app {body.resource_id}")
                executed_action = "manual_reinstate"
                audit_reason = f"Manually reinstated permissions by {current_user.email}. Reinstated from prior snapshot: {bool(prev_acl)}."
            else:
                raise HTTPException(status_code=400, detail=f"Handler does not support reinstate for {body.resource_type}")
        elif action_to_take == "CERTIFY":
            if hasattr(handler, "certify"):
                await handler.certify(body.resource_id)
            else:
                raise HTTPException(status_code=400, detail="Handler does not support certify")
        elif action_to_take == "UNCERTIFY":
            if hasattr(handler, "uncertify"):
                await handler.uncertify(body.resource_id)
            else:
                raise HTTPException(status_code=400, detail="Handler does not support uncertify")
        elif action_to_take == "WARN":
            await handler.warn(body.resource_id, body.reason or "Manual warning")
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported manual action: {action_to_take}")
            
        # Log it to the audit table
        audit_record = EnforcementAuditModel(
            id=str(uuid.uuid4()),
            request_id=request_id,
            resource_id=body.resource_id,
            resource_type=body.resource_type,
            workspace=workspace_name,
            policy_name=body.policy_name,
            severity="MANUAL",
            intended_action=action_to_take,
            executed_action=executed_action,
            reason=audit_reason,
        )
        db.add(audit_record)
        db.commit()
        
    except Exception as e:
        logger.error(f"Failed to execute manual action {action_to_take} on {body.resource_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to execute action: {str(e)}")

    # Reflect the new certification state in the local cache the certification
    # UI reads (DataAsset.certified), so the page updates immediately instead of
    # waiting for (or never getting) the next scheduled sync. We re-read the live
    # UC tag rather than assuming success, so the cache mirrors reality even on
    # partial failures. Best-effort: a refresh hiccup must not fail the action
    # the user already executed against Databricks.
    if (
        body.resource_type in ("data_product", "table")
        and action_to_take in ("CERTIFY", "UNCERTIFY", "KILL")
        and hasattr(handler, "get_certification_status")
    ):
        try:
            from app.db.data_asset import DataAssetModel

            asset = db.query(DataAssetModel).filter(
                DataAssetModel.id == body.resource_id
            ).first()
            if asset:
                asset.certified = await handler.get_certification_status(body.resource_id)
                # Intentionally do NOT touch last_synced_at here. That column
                # backs the certification UI's "Last Policy Run" column, which
                # must mean exactly that — the last Enforcement Sentinel policy
                # evaluation — not a manual certify/uncertify action.
                db.add(asset)
                db.commit()
            else:
                logger.info(
                    f"No cached DataAsset for {body.resource_id}; certification "
                    f"status will refresh on the next data asset sync."
                )
        except Exception as e:
            logger.warning(
                f"Executed {action_to_take} on {body.resource_id} but could not "
                f"refresh cached certification status: {e}"
            )

    return {"status": "success", "message": f"Successfully executed {action_to_take} on {body.resource_id}"}


@router.get("/{request_id}/enforcement-actions", status_code=status.HTTP_200_OK)
def list_enforcement_actions(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Return manual enforcement actions recorded for a run.

    Lets the Sentinel UI durably rehydrate the "Executed" state after a page
    refresh instead of relying on ephemeral client state.
    """
    if not current_user.can("sentinel.view"):
        raise HTTPException(status_code=403, detail="Not authorized to view enforcement actions")

    from app.db.enforcement_audit import EnforcementAuditModel
    from sqlalchemy import or_

    records = (
        db.query(EnforcementAuditModel)
        .filter(
            EnforcementAuditModel.request_id == request_id,
            or_(
                EnforcementAuditModel.executed_action.like("manual_%"),
                EnforcementAuditModel.executed_action.in_(("automated_stop_and_revoke", "skipped_protected")),
            ),
        )
        .order_by(EnforcementAuditModel.created_at.asc())
        .all()
    )
    return [
        {
            "resource_id": r.resource_id,
            "resource_type": r.resource_type,
            "workspace": r.workspace,
            "policy_name": r.policy_name,
            "action": r.intended_action,
            "executed_action": r.executed_action,
            "reason": r.reason,
            "notified_to": getattr(r, "notified_to", None),
            "at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in records
    ]

