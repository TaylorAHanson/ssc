"""Retention for OmniGuard (Enforcement Sentinel) scan runs.

Every scheduled scan is a request row with its findings (``sentinel_findings``,
often tens of thousands of rows), enforcement audit rows, facts (``events``),
approvals, failures and the LangGraph checkpoints keyed by the request id. On a
30-minute schedule that grows without bound. With
``ENFORCEMENT_SENTINEL_RETENTION_DAYS`` set, runs older than that many days are
deleted with everything that belongs to them.

Never deleted: a run that hasn't finished, the newest completed run (so the
OmniGuard page always has a latest report, even after a long pause), and a run
that other requests point to as their parent or root.

The same pass also removes workflow checkpoints left behind by requests that
no longer exist (deleted runs and requests from before deletes removed them);
nothing can read those again, since a checkpoint's thread id is its request id.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Dict, List

from sqlalchemy import exists, or_
from sqlalchemy.orm import Session, aliased

from app.core.config import settings

logger = logging.getLogger(__name__)

SENTINEL_TYPE = "enforcement_sentinel"
_FINISHED = ("completed", "failed", "rejected")
# Runs per transaction: one run's findings can be tens of thousands of rows.
BATCH_RUNS = 20
# Time one pass may spend; a large backlog is worked through over several passes.
PASS_BUDGET_SECONDS = 120.0
# Leftover checkpoint threads deleted per batch.
ORPHAN_BATCH = 200


def retention_days() -> int:
    """ENFORCEMENT_SENTINEL_RETENTION_DAYS; 0 or less = keep every run."""
    try:
        return int(getattr(settings, "ENFORCEMENT_SENTINEL_RETENTION_DAYS", 0) or 0)
    except (TypeError, ValueError):
        return 0


def expired_runs(db: Session, days: int, *, limit: int = BATCH_RUNS) -> List[str]:
    """Ids of finished runs created more than ``days`` days ago that may be deleted, oldest first."""
    from app.db import RequestModel

    if days <= 0:
        return []
    cutoff = datetime.utcnow() - timedelta(days=days)
    newest_completed = (
        db.query(RequestModel.id)
        .filter(RequestModel.type == SENTINEL_TYPE, RequestModel.status == "completed")
        .order_by(RequestModel.created_at.desc())
        .limit(1)
        .scalar()
    )
    child = aliased(RequestModel)
    query = db.query(RequestModel.id).filter(
        RequestModel.type == SENTINEL_TYPE,
        RequestModel.status.in_(_FINISHED),
        RequestModel.created_at < cutoff,
        ~exists().where(or_(child.parent_id == RequestModel.id, child.root_id == RequestModel.id)),
    )
    if newest_completed:
        query = query.filter(RequestModel.id != newest_completed)
    return [run_id for (run_id,) in query.order_by(RequestModel.created_at.asc()).limit(limit).all()]


def delete_runs(db: Session, run_ids: List[str]) -> Dict[str, int]:
    """Delete these runs and every row that belongs to them, in one transaction. Rows deleted per table."""
    from app.db import (
        ApprovalModel,
        EnforcementAuditModel,
        EventModel,
        FailureModel,
        RequestModel,
        SentinelFindingModel,
    )

    if not run_ids:
        return {}
    counts: Dict[str, int] = {}
    try:
        # Children first: SQLite doesn't enforce the CASCADE on findings and audit
        # rows, and events, approvals and failures have no cascade at all.
        for name, model in (
            ("findings", SentinelFindingModel),
            ("audit", EnforcementAuditModel),
            ("events", EventModel),
            ("approvals", ApprovalModel),
            ("failures", FailureModel),
        ):
            counts[name] = int(
                db.query(model).filter(model.request_id.in_(run_ids)).delete(synchronize_session=False) or 0
            )
        counts["runs"] = int(
            db.query(RequestModel)
            .filter(RequestModel.id.in_(run_ids), RequestModel.type == SENTINEL_TYPE)
            .delete(synchronize_session=False) or 0
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return counts


async def _delete_checkpoints(run_ids: List[str]) -> None:
    """A run's workflow checkpoints are keyed by its request id and nothing else reads them once it's finished."""
    from app.workflows.checkpointer import build_checkpointer

    async with build_checkpointer() as cp:
        for run_id in run_ids:
            await cp.adelete_thread(run_id)


def delete_checkpoints_now(run_ids: List[str]) -> None:
    """``_delete_checkpoints`` from synchronous code (an API handler's worker thread). Logs, never raises."""
    import asyncio

    if not run_ids:
        return
    try:
        asyncio.run(_delete_checkpoints(run_ids))
    except Exception as e:  # noqa: BLE001 - the rows are gone; the retention pass sweeps leftovers
        logger.warning("Couldn't delete the workflow checkpoints of %d deleted run(s): %s", len(run_ids), e)


def orphaned_checkpoint_threads(db: Session, *, limit: int = ORPHAN_BATCH) -> List[str]:
    """Checkpoint thread ids with no request row (Postgres only; empty when the tables don't exist yet)."""
    from sqlalchemy import text

    if db.get_bind().dialect.name != "postgresql":
        return []
    if db.execute(text("SELECT to_regclass('checkpoints')")).scalar() is None:
        return []
    rows = db.execute(text(
        "SELECT DISTINCT c.thread_id FROM checkpoints c "
        "WHERE NOT EXISTS (SELECT 1 FROM requests r WHERE r.id = c.thread_id) LIMIT :limit"
    ), {"limit": limit}).all()
    db.rollback()
    return [thread_id for (thread_id,) in rows]


async def prune(*, budget_seconds: float = PASS_BUDGET_SECONDS) -> Dict[str, int]:
    """One retention pass: delete expired runs in batches until none are left or the budget is spent.

    Checkpoints go first, so a failure part-way never leaves checkpoints behind
    that nothing could find again; the run rows are retried on the next pass.
    """
    import asyncio

    from app.db.session import get_lakebase_session

    days = retention_days()
    totals: Dict[str, int] = {}
    if days <= 0:
        return totals
    deadline = time.monotonic() + budget_seconds
    while time.monotonic() < deadline:
        db = get_lakebase_session()
        try:
            run_ids = await asyncio.to_thread(expired_runs, db, days)
            if not run_ids:
                break
            await _delete_checkpoints(run_ids)
            counts = await asyncio.to_thread(delete_runs, db, run_ids)
        finally:
            db.close()
        for name, n in counts.items():
            totals[name] = totals.get(name, 0) + n
        if len(run_ids) < BATCH_RUNS:
            break
    while time.monotonic() < deadline:
        db = get_lakebase_session()
        try:
            threads = await asyncio.to_thread(orphaned_checkpoint_threads, db)
        finally:
            db.close()
        if not threads:
            break
        await _delete_checkpoints(threads)
        totals["orphaned_checkpoint_threads"] = totals.get("orphaned_checkpoint_threads", 0) + len(threads)
        if len(threads) < ORPHAN_BATCH:
            break
    if totals.get("runs") or totals.get("orphaned_checkpoint_threads"):
        logger.info(
            "OmniGuard retention: deleted %d scan run(s) older than %d days (%d findings, %d audit rows) and "
            "the checkpoints of %d request(s) that no longer exist.",
            totals.get("runs", 0), days, totals.get("findings", 0), totals.get("audit", 0),
            totals.get("orphaned_checkpoint_threads", 0),
            extra={"data": {"retention_days": days, **totals}},
        )
    return totals
