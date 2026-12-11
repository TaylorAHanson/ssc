"""History list statuses: waiting for approval, withdrawn, rejected, and how far a written change has synced."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.db import RequestModel
from app.db.base import Base
from app.db.metadata import MetadataChangeSetModel, MetadataEventModel, MetadataObjectModel
from app.services.metadata import history, store

T0 = datetime(2026, 12, 1, 12, 0, 0)


TABLES = [MetadataObjectModel.__table__, MetadataChangeSetModel.__table__, MetadataEventModel.__table__,
          RequestModel.__table__]


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgserver = pytest.importorskip("pixeltable_pgserver")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="delete")
    yield server.get_uri()
    server.cleanup()


# The status query correlates subqueries and groups by a CASE, so it runs on Postgres (as deployed) too.
@pytest.fixture(params=["sqlite", "postgres"])
def db(request):
    if request.param == "sqlite":
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    else:
        engine = create_engine(request.getfixturevalue("pg_uri"))
    Base.metadata.drop_all(engine, tables=TABLES)
    Base.metadata.create_all(engine, tables=TABLES)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    Base.metadata.drop_all(engine, tables=TABLES)
    engine.dispose()


@pytest.fixture(autouse=True)
def enforce_bronze(monkeypatch):
    monkeypatch.setattr(settings, "METADATA_RECONCILE_MODE", "enforce", raising=False)
    monkeypatch.setattr(settings, "METADATA_RECONCILE_CATALOGS", ["sales_*"], raising=False)
    monkeypatch.setattr(settings, "METADATA_ENFORCE_SCHEMAS", ["sales_dev.bronze"], raising=False)


def change_set(db, cs_id, *, request_id=None, at=T0, objects=()):
    db.add(MetadataChangeSetModel(id=cs_id, actor="jane@example.com", source="ui", request_id=request_id,
                                  summary={}, created_at=at))
    for obj in objects:
        db.add(MetadataEventModel(change_set_id=cs_id, object_id=obj.id, fqn_key=obj.fqn_key, action="tag_set",
                                  key="tier", source="ui", created_at=at))
    db.commit()


def obj(db, name, *, status=None, applied_at=None):
    catalog, schema, table = name.split(".")
    row = MetadataObjectModel(id=f"o-{name}", fqn_key=name, securable_type="table", catalog=catalog,
                              schema_name=schema, object_name=table, display_name=name,
                              last_apply_status=status, last_applied_at=applied_at)
    db.add(row)
    db.commit()
    return row


def request(db, request_id, status):
    db.add(RequestModel(id=request_id, type="metadata_change", title="t", status=status))
    db.commit()


def statuses(db):
    page = history.with_status(db, store.list_change_sets(db))
    return {cs.id: (cs.status, cs.sync) for cs in page.items}


def test_a_waiting_request_shows_as_waiting_not_approved(db):
    request(db, "req-1", "pending")
    change_set(db, "claim-1", request_id="req-1")
    assert statuses(db) == {"claim-1": ("waiting_approval", {})}


@pytest.mark.parametrize("request_status, expected", [
    ("rejected", "rejected"), ("failed", "approval_failed"), ("superseded", "withdrawn"), (None, "withdrawn"),
])
def test_a_request_that_ended_without_writing_says_why(db, request_status, expected):
    if request_status:
        request(db, "req-1", request_status)
    change_set(db, "claim-1", request_id="req-1")
    assert statuses(db)["claim-1"][0] == expected


def test_the_empty_record_is_left_out_once_the_approved_change_is_recorded(db):
    request(db, "req-1", "completed")
    change_set(db, "claim-1", request_id="req-1")
    change_set(db, "recorded-1", request_id="req-1", at=T0 + timedelta(hours=1),
               objects=[obj(db, "sales_dev.bronze.orders")])
    assert list(statuses(db)) == ["recorded-1"]


def test_a_written_change_reports_how_far_its_objects_have_synced(db):
    applied = obj(db, "sales_dev.bronze.orders", status="applied", applied_at=T0 + timedelta(minutes=5))
    syncing = obj(db, "sales_dev.bronze.customers", status="pending")
    reported = obj(db, "sales_dev.silver.orders", status="pending")
    change_set(db, "cs-1", objects=[applied, syncing, reported])
    assert statuses(db)["cs-1"] == ("syncing", {"applied": 1, "syncing": 1, "report_only": 1})


def test_an_object_applied_since_the_change_counts_as_applied_even_if_pending_again(db):
    row = obj(db, "sales_dev.bronze.orders", status="pending", applied_at=T0 + timedelta(minutes=5))
    change_set(db, "cs-1", objects=[row])
    assert statuses(db)["cs-1"] == ("applied", {"applied": 1})


def test_a_failure_outranks_everything(db):
    change_set(db, "cs-1", objects=[obj(db, "sales_dev.bronze.orders", status="failed"),
                                    obj(db, "sales_dev.bronze.items", status="applied")])
    assert statuses(db)["cs-1"][0] == "failed"


def test_in_plan_mode_every_unsynced_object_is_report_only(db, monkeypatch):
    monkeypatch.setattr(settings, "METADATA_RECONCILE_MODE", "plan", raising=False)
    change_set(db, "cs-1", objects=[obj(db, "sales_dev.bronze.orders", status="pending")])
    assert statuses(db)["cs-1"] == ("report_only", {"report_only": 1})
