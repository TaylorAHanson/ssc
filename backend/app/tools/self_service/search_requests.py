"""
Tool to search self-service requests, from either side: the ones the caller filed, or
the approvals waiting on them.

One tool instead of two (``search_approvals`` was folded in): an approval is a step
of a request, so both answer "what's going on with my requests?" from one side or
the other. Both sides are scoped to what the caller may see and fail closed without
an identity.
"""
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import or_

from app.core.capabilities import has_capability
from app.db import ApprovalModel, RequestModel
from app.db.session import get_db
from app.services.approval_scope import approval_authority, approval_visibility_filter, parse_csv
from app.tools.mcp import tool


class SearchRequestsInput(BaseModel):
    side: Literal["requester", "approver"] = Field(
        "requester",
        description=(
            "'requester' (default): requests the user filed (an admin who may see every request sees all). "
            "'approver': approval steps assigned or delegated to the user, for 'what's waiting on me?'."
        ),
    )
    query: Optional[str] = Field(None, description="Search term to match against the request's title or ID (optional)")
    status: Optional[str] = Field(
        None,
        description=(
            "Filter by status (optional). A request's: 'pending', 'approved', 'rejected', 'completed', 'failed'. "
            "An approval's: 'pending' (the default on the approver side), 'approved', 'rejected'."
        ),
    )
    request_id: Optional[str] = Field(None, description="A specific request ID (optional)")
    approval_type: Optional[str] = Field(
        None,
        description=(
            "Approver side only: 'manager', 'data_owner', or 'platform_admin' (an Application Admin approval) "
            "(optional)"
        ),
    )
    limit: int = Field(5, ge=1, le=50, description="Maximum number of results to return (default: 5)")


_NO_IDENTITY = {"status": "error", "error": "Cannot search requests without a caller identity."}


@tool(
    name="search_requests",
    description=(
        "Search this app's self-service requests from either side. side='requester' (default) finds requests "
        "the user filed, by title, ID or status. side='approver' lists the approval steps waiting on the user "
        "(pending by default), filterable by approval type or request ID."
    ),
    args_schema=SearchRequestsInput,
)
def search_requests(
    side: str = "requester",
    query: Optional[str] = None,
    status: Optional[str] = None,
    request_id: Optional[str] = None,
    approval_type: Optional[str] = None,
    limit: int = 5,
    _user_email: Optional[str] = None,
    _user_roles: Optional[str] = None,
    _user_entitlements: Optional[str] = None,
) -> Dict[str, Any]:
    # Fail closed. Without a caller identity there is no way to scope the answer, and
    # skipping the filter would hand out other people's request titles and addresses.
    if not _user_email:
        return dict(_NO_IDENTITY)
    db = next(get_db())
    try:
        if side == "approver":
            return _approvals(db, query, status or "pending", request_id, approval_type, limit,
                              _user_email, _user_roles, _user_entitlements)
        return _requests(db, query, status, request_id, limit, _user_email, _user_roles)
    finally:
        db.close()


def _matches_text(query: Optional[str]):
    term = f"%{query}%"
    return or_(RequestModel.title.ilike(term), RequestModel.id.ilike(term))


def _requests(db: Any, query: Optional[str], status: Optional[str], request_id: Optional[str], limit: int,
              email: str, roles: Optional[str]) -> Dict[str, Any]:
    q = db.query(RequestModel)
    # Only someone who may see every request gets more than their own.
    if not has_capability(parse_csv(roles), "requests.view_all"):
        q = q.filter(RequestModel.requester_email == email)
    if query:
        q = q.filter(_matches_text(query))
    if request_id:
        q = q.filter(RequestModel.id == request_id)
    if status:
        q = q.filter(RequestModel.status == status.lower())
    rows = q.order_by(RequestModel.created_at.desc()).limit(limit).all()
    requests = [
        {
            "id": r.id,
            "title": r.title,
            "type": r.type,
            "status": r.status,
            "current_state": r.current_state,
            "created_at": r.created_at.isoformat(),
            "updated_at": r.updated_at.isoformat(),
        }
        for r in rows
    ]
    return {"side": "requester", "count": len(requests), "requests": requests}


def _approvals(db: Any, query: Optional[str], status: str, request_id: Optional[str], approval_type: Optional[str],
               limit: int, email: str, roles: Optional[str], entitlements: Optional[str]) -> Dict[str, Any]:
    q = db.query(ApprovalModel, RequestModel).join(RequestModel, ApprovalModel.request_id == RequestModel.id)
    # Always scoped. Absent roles/entitlements this narrows to the approvals assigned
    # or delegated to the caller personally, rather than widening to everyone's.
    role_list, entitlement_list = parse_csv(roles), parse_csv(entitlements)
    q = q.filter(approval_visibility_filter(email, roles=role_list, entitlements=entitlement_list))
    if status:
        q = q.filter(ApprovalModel.status == status.lower())
    if approval_type:
        q = q.filter(ApprovalModel.approval_type == approval_type.lower())
    if request_id:
        q = q.filter(ApprovalModel.request_id == request_id)
    if query:
        q = q.filter(_matches_text(query))
    rows = q.order_by(ApprovalModel.created_at.desc()).limit(limit).all()
    approvals = [
        {
            "approval_id": approval.id,
            "request_id": approval.request_id,
            "request_title": request.title,
            "request_type": request.type,
            "approval_type": approval.approval_type,
            "status": approval.status,
            # Seeing an approval (an admin sees every one of its type) doesn't make
            # the user one of its approvers.
            "you_can_act": approval_authority(
                approval, email=email, roles=role_list, entitlements=entitlement_list,
            ) is not None,
            "requested_by": approval.requested_by,
            "created_at": approval.created_at.isoformat(),
        }
        for approval, request in rows
    ]
    return {"side": "approver", "count": len(approvals), "approvals": approvals}

