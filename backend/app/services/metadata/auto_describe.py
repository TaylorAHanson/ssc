"""Automatic descriptions for newly adopted tables (METADATA_AI_AUTO_DESCRIBE).

When a table starts being managed (``changes._adopt``: the reconciler's new-object
policy, or an admin's Adopt) with no description, or with columns that have none,
it is queued in ``metadata_describe_queue``. The poller leader drains the queue:

1. Descriptions the same table already has in another environment are copied,
   production first, so a table reads the same everywhere (source ``system``).
2. What is still empty is written by the model, with the same prompt and limits
   as the AI generate button (``describe``), and saved straight away as the
   system actor with source ``ai``, so Activity shows it was never reviewed.

Only empty descriptions are filled. Each write expects the version it read, so a
description someone typed in the meantime is never replaced. At most
METADATA_AI_AUTO_DESCRIBE_PER_HOUR tables call the model per hour; the rest wait.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.metadata import SOURCE_AI, SOURCE_SYSTEM, MetadataDescribeQueueModel, MetadataSyncStateModel
from app.services.metadata import authz, describe, environments, errors, store
from app.services.metadata.types import RELATION_TYPES, ChangeItem, DesiredState, ObjectKey

logger = logging.getLogger(__name__)

_BUDGET_KEY = "auto_describe:budget"
# Tables taken from the queue per pass; the hourly budget caps the model calls.
_BATCH = 10
_MAX_ATTEMPTS = 5
_RETRY_AFTER = timedelta(minutes=15)

AI_REASON = ("Written by AI when this table started being managed here without a description. Not reviewed by a "
             "person: check it and edit it if it's wrong.")


def enabled() -> bool:
    return bool(getattr(settings, "METADATA_AI_AUTO_DESCRIBE", False)) and describe.enabled()


def _per_hour() -> int:
    try:
        value = int(getattr(settings, "METADATA_AI_AUTO_DESCRIBE_PER_HOUR", 60))
    except (TypeError, ValueError):
        return 60
    return value if value > 0 else 60


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _blank(value: Optional[str]) -> bool:
    return not (value or "").strip()


# --- Queue -----------------------------------------------------------------------------------


def enqueue(db: Session, relation_keys: Sequence[str]) -> int:
    """Queue these relations (flushed, not committed: it joins the caller's transaction). Returns how many are new."""
    if not relation_keys or not enabled():
        return 0
    wanted = list(dict.fromkeys(k for k in relation_keys if k))
    have = set(db.scalars(select(MetadataDescribeQueueModel.fqn_key)
                          .where(MetadataDescribeQueueModel.fqn_key.in_(wanted))))
    now = _now()
    added = [k for k in wanted if k not in have]
    for key in added:
        db.add(MetadataDescribeQueueModel(fqn_key=key, enqueued_at=now, not_before=now))
    if added:
        db.flush()
        logger.info("Metadata: queued %d adopted table(s) for automatic descriptions", len(added))
    return len(added)


def _budget_left(db: Session, now: datetime) -> int:
    row = db.get(MetadataSyncStateModel, _BUDGET_KEY)
    hour = now.strftime("%Y-%m-%dT%H")
    used = int((row.value or {}).get("used", 0)) if row is not None and (row.value or {}).get("hour") == hour else 0
    return max(_per_hour() - used, 0)


def _spend(db: Session, now: datetime) -> None:
    row = db.get(MetadataSyncStateModel, _BUDGET_KEY)
    hour = now.strftime("%Y-%m-%dT%H")
    used = int((row.value or {}).get("used", 0)) if row is not None and (row.value or {}).get("hour") == hour else 0
    if row is None:
        db.add(MetadataSyncStateModel(key=_BUDGET_KEY, value={"hour": hour, "used": used + 1}))
    else:
        row.value = {"hour": hour, "used": used + 1}
    db.flush()


# --- One table -------------------------------------------------------------------------------


def _counterpart_descriptions(db: Session, key: ObjectKey) -> Tuple[Optional[Tuple[str, str]], Dict[str, Tuple[str, str]]]:
    """The table's and each column's description in other environments, production first.

    ((description, environment) or None, {column name lowercased: (description, environment)}).
    """
    others = environments.counterparts(key)
    order = [e.key for e in reversed(environments.environments())]
    table: Optional[Tuple[str, str]] = None
    columns: Dict[str, Tuple[str, str]] = {}
    for env in sorted(others, key=lambda e: order.index(e) if e in order else len(order)):
        other = others[env]
        obj = store.get_object(db, other.fqn_key)
        if obj is None or obj.status != "active":
            continue
        if table is None and not _blank(obj.comment.value):
            table = (obj.comment.value, env)
        for col in store.get_columns(db, other.fqn_key):
            name = (col.key.column_name or "").lower()
            if name and name not in columns and not _blank(col.comment.value):
                columns[name] = (col.comment.value, env)
    return table, columns


def _item(obj: DesiredState, comment: str) -> ChangeItem:
    return ChangeItem(
        fqn_key=obj.fqn_key, name=obj.key.name, column=obj.key.column_name, securable_type=obj.securable_type,
        environment=obj.environment, object_exists=True, object_state=obj.object_state, field="comment",
        action="comment_set", before=obj.comment.value, before_exists=obj.comment.value is not None,
        before_version=obj.comment.version, after=comment,
    )


def _write(db: Session, items: List[ChangeItem], *, source: str, reason: str) -> None:
    if items:
        store.write_items(db, items, actor=authz.system_actor(), source=source, reason=reason, commit=False)


async def describe_one(db: Session, fqn_key: str, *, client=None, budget: Optional[int] = None) -> str:
    """Fill the empty descriptions of one queued table. Returns what happened:

    ``done`` (nothing left to do, or written), ``waiting`` (the model is needed but the
    hour's budget is spent), ``retry`` (the model failed for some or all of it).
    Writes are flushed, not committed.
    """
    obj = store.get_object(db, fqn_key)
    if obj is None or obj.status != "active" or obj.securable_type not in RELATION_TYPES:
        return "done"
    columns = store.get_columns(db, fqn_key)
    empty_table = _blank(obj.comment.value)
    empty_columns = [c for c in columns if _blank(c.comment.value) and c.key.column_name]
    if not empty_table and not empty_columns:
        return "done"

    copied_table, copied_columns = _counterpart_descriptions(db, obj.key)
    copies: List[ChangeItem] = []
    sources: Dict[str, str] = {}
    if empty_table and copied_table:
        copies.append(_item(obj, copied_table[0]))
        sources[obj.fqn_key] = copied_table[1]
        empty_table = False
    still_empty: List[DesiredState] = []
    for col in empty_columns:
        found = copied_columns.get(col.key.column_name.lower())
        if found:
            copies.append(_item(col, found[0]))
        else:
            still_empty.append(col)
    if copies:
        envs = sorted({e for _, e in [copied_table or ("", ""), *copied_columns.values()] if e})
        _write(db, copies, source=SOURCE_SYSTEM,
               reason=f"Copied from the same table in {', '.join(envs)} when this table started being managed here.")

    if not empty_table and not still_empty:
        return "done"
    if budget is not None and budget <= 0:
        return "waiting"
    _spend(db, _now())
    try:
        plan = describe.system_plan(db, obj.key, columns=[c.key.column_name for c in still_empty],
                                    include_table=empty_table)
        result = await describe.generate(plan, client=client)
    except errors.NotFound:
        return "done"
    except describe.ModelUnavailable:
        return "retry"

    by_name = {c.key.column_name.lower(): c for c in still_empty}
    written: List[ChangeItem] = []
    if empty_table and result.table:
        written.append(_item(obj, result.table))
    for name, text in result.columns.items():
        col = by_name.get(name.lower())
        if col is not None and not _blank(text):
            written.append(_item(col, text))
    _write(db, written, source=SOURCE_AI, reason=AI_REASON)
    logger.info("Metadata: automatic descriptions for %s: %d copied, %d written by AI", obj.key.name,
                len(copies), len(written),
                extra={"data": {"object": fqn_key, "copied": len(copies), "written": len(written),
                                "model": result.model}})
    return "retry" if any(s.reason == "model_error" for s in result.skipped) else "done"


def _due(db: Session) -> bool:
    return db.execute(select(MetadataDescribeQueueModel.id)
                      .where(MetadataDescribeQueueModel.not_before <= _now()).limit(1)).first() is not None


# --- The poller's pass -----------------------------------------------------------------------


async def drain(db: Session, *, client=None, limit: int = _BATCH) -> Dict[str, int]:
    """Describe up to ``limit`` due tables. Commits after each one."""
    counts = {"done": 0, "waiting": 0, "retry": 0, "conflict": 0, "failed": 0}
    if not enabled():
        return counts
    now = _now()
    rows = list(db.scalars(
        select(MetadataDescribeQueueModel).where(MetadataDescribeQueueModel.not_before <= now)
        .order_by(MetadataDescribeQueueModel.enqueued_at, MetadataDescribeQueueModel.id).limit(limit)
    ))
    for row in rows:
        fqn_key, attempts = row.fqn_key, row.attempts
        try:
            outcome = await describe_one(db, fqn_key, client=client, budget=_budget_left(db, _now()))
            error = None
        except errors.VersionConflict:
            # Someone described it meanwhile; look again next time, filling only what is still empty.
            db.rollback()
            outcome, error = "conflict", "A description changed while it was being written."
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("Metadata: automatic descriptions for %s failed: %s", fqn_key, exc, exc_info=True)
            outcome, error = "failed", str(exc)[:500]
        counts[outcome] += 1
        row = db.scalars(select(MetadataDescribeQueueModel)
                         .where(MetadataDescribeQueueModel.fqn_key == fqn_key)).first()
        if row is None:
            db.commit()
            continue
        if outcome == "done":
            db.delete(row)
        elif outcome == "waiting":
            # The hour's budget is spent: leave the rest of the batch for later too.
            db.commit()
            break
        elif attempts + 1 >= _MAX_ATTEMPTS:
            logger.warning("Metadata: gave up on automatic descriptions for %s after %d attempts", fqn_key,
                           attempts + 1)
            db.delete(row)
        else:
            row.attempts = attempts + 1
            row.last_error = error or "The model couldn't describe all of it."
            row.not_before = _now() + _RETRY_AFTER * (attempts + 1)
        db.commit()
    if any(counts.values()):
        logger.info("Metadata: automatic descriptions pass: %s", counts, extra={"data": counts})
    return counts


async def drain_task() -> None:
    """Poller entry point (leader only). Never raises.

    The pass runs in a worker thread with its own event loop, so its database reads and
    writes don't block the poller's loop.
    """
    await asyncio.to_thread(_drain_in_thread)


def _drain_in_thread() -> None:
    from app.core import settings_store
    from app.db.session import get_lakebase_session

    db = get_lakebase_session()
    try:
        # Pick up the switch saved on another replica, as the reconciler does.
        settings_store.refresh_overrides(db, "METADATA_")
        db.commit()
        if enabled() and _due(db):
            asyncio.run(drain(db))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.error("Metadata automatic descriptions pass failed: %s", exc, exc_info=True)
    finally:
        db.close()

