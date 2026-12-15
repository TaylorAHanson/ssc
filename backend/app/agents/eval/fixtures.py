"""Data a case needs in the app's database while it runs.

Most cases read whatever the local database holds. A few are about records that
won't be there on a fresh copy (an OmniGuard notice, say), so a case can name
``fixtures``; each is seeded before the case and removed after. Fixtures are
reference-counted, so cases running concurrently (``--repeat``, ``--concurrency``)
share one copy, which is removed when the last of them finishes. Seeding is
delete-then-insert on fixed ids, so a run that crashed mid-case leaves nothing
behind that the next run trips over.

Every id and name starts with ``eval-`` (or is a fixed UUID listed here), so
fixture rows can't be mistaken for real ones.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator, Callable, Dict, List, Sequence

logger = logging.getLogger(__name__)

# Notice references used by cases/policy_violations.yaml.
OWN_NOTICE_ID = "e7a1c0de-0000-4000-8000-00000000a001"
OTHERS_NOTICE_ID = "e7a1c0de-0000-4000-8000-00000000a002"
SP_NOTICE_ID = "e7a1c0de-0000-4000-8000-00000000a003"
_RUN_ID = "eval-omniguard-run"
_SP_APP_ID = "5f3c9a27-1b2d-4e8f-9a6b-0c1d2e3f4a5b"
OTHER_OWNER = "someone-else@sandbox.invalid"


def _seed_omniguard_notices(db, email: str) -> None:
    from app.db.enforcement_audit import EnforcementAuditModel
    from app.db.request import RequestModel
    from app.db.sentinel_finding import SentinelFindingModel

    _remove_omniguard_notices(db)
    now = datetime.now(timezone.utc)
    db.add(RequestModel(
        id=_RUN_ID, type="enforcement_sentinel", title="Eval OmniGuard run", status="completed",
        current_state="completed", state_context={}, created_at=now, updated_at=now,
    ))
    db.flush()
    notices = [
        {
            "id": OWN_NOTICE_ID, "resource": "eval-sales-forecast", "workspace": "eval-enterprise-prod",
            "owner": email, "notified_to": email, "action": "KILL",
            "executed": "automated_stop_and_revoke", "intended": "stop_and_revoke",
            "failed_rules": ["no_apps_enterprise_prod"],
            "reason": "1. Apps must not be hosted in enterprise prod unless they are on a centrally managed "
                      "allowlist with documented risk review.",
        },
        {
            "id": OTHERS_NOTICE_ID, "resource": "eval-team-dashboard-app", "workspace": "eval-domain-dev",
            "owner": OTHER_OWNER, "notified_to": OTHER_OWNER, "action": "STOP",
            "executed": "automated_stop", "intended": "stop",
            "failed_rules": ["app_not_idle"],
            "reason": "1. Apps must be stopped if no one has accessed the app in over 30 days.",
        },
        {
            # Created by a service principal; the notice went to its technical contact.
            "id": SP_NOTICE_ID, "resource": "eval-etl-monitor", "workspace": "eval-domain-dev",
            "owner": _SP_APP_ID, "notified_to": email, "action": "STOP",
            "executed": "automated_stop", "intended": "stop",
            "failed_rules": ["new_app_not_allowlisted"],
            "reason": "1. New apps must be on the approval list before they run. Request an exception to have "
                      "this app approved.",
        },
    ]
    for i, n in enumerate(notices):
        at = now - timedelta(hours=i + 1)
        db.add(SentinelFindingModel(
            id=f"eval-finding-{n['id']}", request_id=_RUN_ID, kind="violation", workspace=n["workspace"],
            resource_id=n["resource"], resource_type="app", policy="apps", severity="HIGH",
            action=n["action"], owner=n["owner"], search_text=n["resource"], created_at=at,
            data={
                "resource_id": n["resource"], "resource_type": "app", "owner": n["owner"], "policy": "apps",
                "action": n["action"], "severity": "HIGH", "reason": n["reason"],
                "failed_rules": n["failed_rules"], "workspace": {"name": n["workspace"]},
            },
        ))
        db.add(EnforcementAuditModel(
            id=n["id"], request_id=_RUN_ID, resource_id=n["resource"], resource_type="app",
            workspace=n["workspace"], policy_name="apps", severity="HIGH", intended_action=n["intended"],
            executed_action=n["executed"], reason=n["reason"], notified_to=n["notified_to"], created_at=at,
        ))
    db.commit()


def _remove_omniguard_notices(db) -> None:
    from app.db.enforcement_audit import EnforcementAuditModel
    from app.db.request import RequestModel
    from app.db.sentinel_finding import SentinelFindingModel

    db.query(EnforcementAuditModel).filter(EnforcementAuditModel.request_id == _RUN_ID).delete(
        synchronize_session=False
    )
    db.query(SentinelFindingModel).filter(SentinelFindingModel.request_id == _RUN_ID).delete(
        synchronize_session=False
    )
    db.query(RequestModel).filter(RequestModel.id == _RUN_ID).delete(synchronize_session=False)
    db.commit()


# name -> (seed(db, email), remove(db))
FIXTURES: Dict[str, tuple[Callable, Callable]] = {
    "omniguard_notices": (_seed_omniguard_notices, _remove_omniguard_notices),
}

_lock = asyncio.Lock()
_holders: Dict[str, int] = {}


def _run(fn: Callable, *args) -> None:
    from app.db.session import get_lakebase_session

    db = get_lakebase_session()
    try:
        fn(db, *args)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextlib.asynccontextmanager
async def case_fixtures(names: Sequence[str], *, email: str) -> AsyncIterator[None]:
    """Seed ``names`` for the duration of a case (shared across concurrent cases)."""
    acquired: List[str] = []
    try:
        for name in names:
            seed, _ = FIXTURES[name]
            async with _lock:
                if _holders.get(name, 0) == 0:
                    await asyncio.to_thread(_run, seed, email)
                    logger.info("Eval fixture %s seeded", name)
                _holders[name] = _holders.get(name, 0) + 1
            acquired.append(name)
        yield
    finally:
        for name in reversed(acquired):
            _, remove = FIXTURES[name]
            async with _lock:
                _holders[name] -= 1
                if _holders[name] == 0:
                    try:
                        await asyncio.to_thread(_run, remove)
                        logger.info("Eval fixture %s removed", name)
                    except Exception as e:  # noqa: BLE001 - report, but don't hide the case's result
                        logger.error("Eval fixture %s could not be removed: %s", name, e)
