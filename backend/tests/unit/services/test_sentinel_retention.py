"""OmniGuard scan retention: which runs expire, what's kept, and that a run goes with everything it owns."""
import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.db  # noqa: F401  (registers every model)
from app.core.config import settings
from app.db import (
    ApprovalModel,
    EnforcementAuditModel,
    EventModel,
    FailureModel,
    RequestModel,
    SentinelFindingModel,
)
from app.db.base import Base
from app.services import sentinel_retention as retention

NOW = datetime.utcnow()


@pytest.fixture
def factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture
def db(factory):
    session = factory()
    yield session
    session.close()


def run(db, run_id, *, days_old, status="completed", type_="enforcement_sentinel", children=True, parent=None):
    at = NOW - timedelta(days=days_old)
    db.add(RequestModel(id=run_id, type=type_, title="t", status=status, created_at=at, updated_at=at,
                        parent_id=parent))
    if children:
        db.add(SentinelFindingModel(id=f"{run_id}-f", request_id=run_id, kind="violation", data={}))
        db.add(EnforcementAuditModel(id=f"{run_id}-a", request_id=run_id, resource_id="r", resource_type="job",
                                     policy_name="p", severity="high", intended_action="notify",
                                     executed_action="notified"))
        db.add(EventModel(id=f"{run_id}-e", request_id=run_id, event_type="request_submitted", event_data={}))
        db.add(FailureModel(id=f"{run_id}-x", request_id=run_id, error_message="boom"))
    db.commit()


def ids(db, model, column="request_id"):
    return sorted({getattr(r, column) for r in db.query(model).all()})


def test_finished_runs_past_the_period_expire_oldest_first(db):
    run(db, "old-2", days_old=40)
    run(db, "old-1", days_old=50, status="failed")
    run(db, "recent", days_old=5)
    run(db, "newest", days_old=1)
    assert retention.expired_runs(db, 30) == ["old-1", "old-2"]


def test_unfinished_runs_other_types_and_runs_with_children_are_kept(db):
    run(db, "running", days_old=60, status="processing", children=False)
    run(db, "not-sentinel", days_old=60, type_="workspace_access", children=False)
    run(db, "parent", days_old=60, children=False)
    run(db, "child", days_old=1, type_="workspace_access", children=False, parent="parent")
    run(db, "newest", days_old=1, children=False)
    assert retention.expired_runs(db, 30) == []


def test_the_newest_completed_run_is_kept_however_old(db):
    run(db, "only-report", days_old=200)
    run(db, "later-failure", days_old=100, status="failed")
    assert retention.expired_runs(db, 30) == ["later-failure"]


def test_zero_days_keeps_everything(db):
    run(db, "ancient", days_old=900)
    run(db, "newest", days_old=1)
    assert retention.expired_runs(db, 0) == []


def test_deleting_a_run_removes_everything_it_owns_and_nothing_else(db):
    run(db, "old", days_old=40)
    run(db, "keep", days_old=1)
    db.add(ApprovalModel(id="old-ap", request_id="old", status="approved"))
    db.commit()

    counts = retention.delete_runs(db, ["old"])

    assert counts == {"findings": 1, "audit": 1, "events": 1, "approvals": 1, "failures": 1, "runs": 1}
    assert [r.id for r in db.query(RequestModel).all()] == ["keep"]
    for model in (SentinelFindingModel, EnforcementAuditModel, EventModel, FailureModel):
        assert ids(db, model) == ["keep"]
    assert db.query(ApprovalModel).count() == 0


def test_a_pass_works_through_the_backlog_in_batches_checkpoints_first(factory, monkeypatch):
    db = factory()
    for n in range(5):
        run(db, f"old-{n}", days_old=40 + n)
    run(db, "newest", days_old=1)
    db.close()
    deleted_threads = []

    async def fake_checkpoints(run_ids):
        deleted_threads.extend(run_ids)

    monkeypatch.setattr(settings, "ENFORCEMENT_SENTINEL_RETENTION_DAYS", 30, raising=False)
    monkeypatch.setattr(retention, "BATCH_RUNS", 2)
    monkeypatch.setattr(retention, "_delete_checkpoints", fake_checkpoints)
    monkeypatch.setattr("app.db.session.get_lakebase_session", factory)

    totals = asyncio.run(retention.prune())

    assert totals["runs"] == 5 and totals["findings"] == 5
    assert sorted(deleted_threads) == [f"old-{n}" for n in range(5)]
    check = factory()
    assert [r.id for r in check.query(RequestModel).all()] == ["newest"]
    check.close()


def test_a_pass_does_nothing_when_retention_is_off(monkeypatch):
    monkeypatch.setattr(settings, "ENFORCEMENT_SENTINEL_RETENTION_DAYS", 0, raising=False)

    def boom():
        raise AssertionError("no database work when retention is off")

    monkeypatch.setattr("app.db.session.get_lakebase_session", boom)
    assert asyncio.run(retention.prune()) == {}


def test_leftover_checkpoints_of_missing_requests_are_found_on_postgres(tmp_path):
    pgserver = pytest.importorskip("pixeltable_pgserver")
    from sqlalchemy import text

    server = pgserver.get_server(tmp_path / "pg", cleanup_mode="delete")
    try:
        engine = create_engine(server.get_uri())
        Base.metadata.create_all(engine, tables=[RequestModel.__table__])
        session = sessionmaker(bind=engine)()
        assert retention.orphaned_checkpoint_threads(session) == []  # no checkpoint table yet
        session.execute(text("CREATE TABLE checkpoints (thread_id text, checkpoint_id text)"))
        session.add(RequestModel(id="req-live", type="enforcement_sentinel", title="t", status="completed"))
        session.execute(text("INSERT INTO checkpoints VALUES ('req-live', '1'), ('req-gone', '1'), ('req-gone', '2')"))
        session.commit()

        assert retention.orphaned_checkpoint_threads(session) == ["req-gone"]
        session.close()
        engine.dispose()
    finally:
        server.cleanup()
