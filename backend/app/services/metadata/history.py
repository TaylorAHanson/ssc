"""Status of each change set on the History list.

A change waiting for approval is only an idempotency record (no events) linked to its
request, so its status comes from that request. A written change's status comes from
the objects it touched, as the reconciler last recorded them: applied, waiting to
sync, only reported (the sync doesn't write there), or failed.

Read only: nothing here writes, and it reads only what the reconciler already records.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.db.metadata import OBJECT_ACTIVE, MetadataChangeSetModel, MetadataEventModel, MetadataObjectModel
from app.services.metadata import reconciler, scope
from app.services.metadata.types import ChangeSet, ChangeSetPage, ChangeSetStatus

# Request statuses that end a request without its change being written.
_REQUEST_STATUSES: Dict[str, ChangeSetStatus] = {
    "rejected": "rejected",
    "failed": "approval_failed",
    "superseded": "withdrawn",
}


def _waiting_status(request_status: Optional[str], found: bool) -> Optional[ChangeSetStatus]:
    if not found:
        return "withdrawn"
    if request_status == "completed":
        return None
    return _REQUEST_STATUSES.get(request_status or "", "waiting_approval")


def _syncs(catalog: str, schema_name: Optional[str], mode: str, wanted: List[str]) -> bool:
    """Whether the reconciler writes this object's tags (else they're only reported)."""
    if mode != "enforce" or not scope.manages(catalog):
        return False
    return scope.enforces(f"{catalog}.{schema_name}" if schema_name else catalog, wanted)


def _status_from_counts(counts: Dict[str, int]) -> Optional[ChangeSetStatus]:
    for status in ("failed", "syncing", "report_only", "applied"):
        if counts.get(status):
            return status  # type: ignore[return-value]
    return None


def with_status(db: Session, page: ChangeSetPage) -> ChangeSetPage:
    """``page`` with ``status`` and ``sync`` set on each change set."""
    from app.db import RequestModel

    ids = [cs.id for cs in page.items]
    if not ids:
        return page
    E, O, CS = MetadataEventModel, MetadataObjectModel, MetadataChangeSetModel
    state = case(
        (O.last_apply_status == "failed", "failed"),
        (or_(O.last_apply_status == "applied", O.last_applied_at >= CS.created_at), "applied"),
        else_="pending",
    ).label("state")
    rows = (
        db.query(E.change_set_id, O.catalog, O.schema_name, state, func.count(func.distinct(O.id)))
        .join(O, O.id == E.object_id)
        .join(CS, CS.id == E.change_set_id)
        .filter(E.change_set_id.in_(ids), O.status == OBJECT_ACTIVE)
        .group_by(E.change_set_id, O.catalog, O.schema_name, state)
        .all()
    )
    has_events = {cs_id for (cs_id,) in db.query(E.change_set_id).filter(E.change_set_id.in_(ids)).distinct()}
    mode, wanted = reconciler.current_mode(), scope.enforce_patterns()
    counts: Dict[str, Dict[str, int]] = {}
    for cs_id, catalog, schema_name, st, n in rows:
        if st == "pending":
            st = "syncing" if _syncs(catalog, schema_name, mode, wanted) else "report_only"
        bucket = counts.setdefault(cs_id, {})
        bucket[st] = bucket.get(st, 0) + int(n)

    waiting_ids = {cs.request_id for cs in page.items if cs.id not in has_events and cs.request_id}
    requests = dict(
        db.query(RequestModel.id, RequestModel.status).filter(RequestModel.id.in_(waiting_ids)).all()
    ) if waiting_ids else {}

    items: List[ChangeSet] = []
    for cs in page.items:
        if cs.id in has_events:
            sync = counts.get(cs.id, {})
            items.append(cs.model_copy(update={"sync": sync, "status": _status_from_counts(sync)}))
        elif cs.request_id:
            items.append(cs.model_copy(update={
                "status": _waiting_status(requests.get(cs.request_id), cs.request_id in requests),
            }))
        else:
            items.append(cs)
    return page.model_copy(update={"items": items})
