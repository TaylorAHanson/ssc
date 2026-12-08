"""Automatic descriptions for adopted tables (``services/metadata/auto_describe.py``): what is queued,
what is copied from other environments, what the model writes, the hourly cap and retries. The model is a fake."""
import asyncio
import json
from datetime import datetime, timezone

import pytest

from app.core.config import settings
from app.db.metadata import MetadataDescribeQueueModel, MetadataObjectModel, MetadataObservedModel
from app.services.metadata import auto_describe, authz, changes, store
from app.services.metadata.types import ObjectKey

DEV = "sales_dev.crm.customers"
PRD = "sales_prd.crm.customers"


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "METADATA_AI_DESCRIPTIONS", True)
    monkeypatch.setattr(settings, "METADATA_AI_AUTO_DESCRIBE", True)
    monkeypatch.setattr(settings, "METADATA_AI_AUTO_DESCRIBE_PER_HOUR", 60)
    monkeypatch.setattr(settings, "METADATA_AI_DESCRIPTION_ENDPOINT", "")
    monkeypatch.setattr(settings, "METADATA_AI_DESCRIPTION_MAX_COLUMNS", 200)
    monkeypatch.setattr(settings, "METADATA_AI_DESCRIPTION_BATCH_SIZE", 50)
    monkeypatch.setattr(settings, "METADATA_AI_DESCRIPTION_GUIDANCE", "")
    monkeypatch.setattr(settings, "METADATA_RECONCILE_CATALOGS", [])
    monkeypatch.setattr(settings, "METADATA_ADOPT_MAX_READ_AGE_MINUTES", 0)
    monkeypatch.setattr(settings, "METADATA_ENVIRONMENTS", [
        {"key": k, "catalog_pattern": "{base}_" + k, "catalogs": "", "approval": "sensitive"}
        for k in ("dev", "tst", "prd")])


class FakeLLM:
    endpoint_name = "fake-model"

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    async def generate_response(self, messages, tools=None, temperature=0.7, max_tokens=2000):
        self.calls.append(messages)
        if self.fail:
            return {"role": "assistant", "content": "error", "is_error": True}
        doc = _doc(messages)
        return {"role": "assistant", "content": json.dumps({
            "table": "One row per customer." if doc["describe_table"] else None,
            "columns": {c["name"]: f"About {c['name']}." for c in doc["describe"]},
        })}


def _doc(messages):
    text = messages[-1]["content"]
    return json.loads(text[text.index("{"): text.rindex("}") + 1])


def _snap(db, name, column=None, *, comment=None, data_type="STRING"):
    key = ObjectKey.parse(name, column)
    parent = key.parent()
    db.add(MetadataObservedModel(
        fqn_key=key.fqn_key, securable_type="column" if column else "table", catalog=key.catalog,
        schema_name=key.schema_name, object_name=key.object_name, column_name=key.column_name,
        parent_key=parent.fqn_key if parent else None, display_name=key.display, tags={},
        comment=comment, present=True, data_type=data_type if column else None,
        table_type=None if column else "MANAGED", observed_at=datetime(2026, 1, 1),
    ))
    db.flush()


def _table(db, name, *, comment=None, columns=(("id", "Unique id"), ("email", None))):
    _snap(db, name, comment=comment)
    for col, text in columns:
        _snap(db, name, col, comment=text)


def _adopt(db, name):
    changes.adopt_observed(db, [ObjectKey.parse(name).fqn_key], reason="test")


def _queued(db):
    return sorted(r.fqn_key for r in db.query(MetadataDescribeQueueModel))


def _row(db, name, column=None):
    return db.query(MetadataObjectModel).filter_by(fqn_key=ObjectKey.parse(name, column).fqn_key).one()


def _drain(db, llm):
    return asyncio.run(auto_describe.drain(db, client=llm))


def test_adopting_a_table_without_descriptions_queues_it(db_session):
    _table(db_session, DEV)
    _table(db_session, "sales_dev.crm.described", comment="Fine", columns=(("id", "Unique id"),))
    _adopt(db_session, DEV)
    _adopt(db_session, "sales_dev.crm.described")
    assert _queued(db_session) == [DEV]


def test_nothing_is_queued_while_it_is_off(db_session, monkeypatch):
    monkeypatch.setattr(settings, "METADATA_AI_AUTO_DESCRIBE", False)
    _table(db_session, DEV)
    _adopt(db_session, DEV)
    assert _queued(db_session) == []


def test_the_model_fills_only_the_empty_descriptions_and_marks_them_ai(db_session):
    _table(db_session, DEV)
    _adopt(db_session, DEV)
    llm = FakeLLM()

    assert _drain(db_session, llm)["done"] == 1

    table, email, id_ = _row(db_session, DEV), _row(db_session, DEV, "email"), _row(db_session, DEV, "id")
    assert (table.comment, table.comment_source, table.comment_set_by_type) == ("One row per customer.", "ai", "system")
    assert (email.comment, email.comment_source) == ("About email.", "ai")
    assert (id_.comment, id_.comment_source) == ("Unique id", "adopt")
    assert [c["name"] for c in _doc(llm.calls[0])["describe"]] == ["email"]
    assert _queued(db_session) == []


def test_descriptions_from_another_environment_are_copied_instead(db_session):
    _table(db_session, PRD, comment="Customers in production", columns=(("id", "Unique id"), ("email", "Their email")))
    _adopt(db_session, PRD)
    _table(db_session, DEV)
    _adopt(db_session, DEV)
    llm = FakeLLM()

    _drain(db_session, llm)

    assert llm.calls == []
    table, email = _row(db_session, DEV), _row(db_session, DEV, "email")
    assert (table.comment, table.comment_source) == ("Customers in production", "system")
    assert (email.comment, email.comment_source) == ("Their email", "system")


def test_a_description_typed_after_queueing_is_kept(db_session):
    _table(db_session, DEV)
    _adopt(db_session, DEV)
    obj = store.get_object(db_session, DEV)
    item = auto_describe._item(obj, "Typed by Jane")
    store.write_items(db_session, [item], actor=authz.system_actor(), source="ui")

    _drain(db_session, FakeLLM())

    assert _row(db_session, DEV).comment == "Typed by Jane"
    assert _row(db_session, DEV, "email").comment == "About email."


def test_the_hourly_budget_holds_the_rest_back(db_session, monkeypatch):
    monkeypatch.setattr(settings, "METADATA_AI_AUTO_DESCRIBE_PER_HOUR", 1)
    _table(db_session, DEV)
    _table(db_session, "sales_dev.crm.orders")
    _adopt(db_session, DEV)
    _adopt(db_session, "sales_dev.crm.orders")
    llm = FakeLLM()

    counts = _drain(db_session, llm)

    assert (counts["done"], counts["waiting"], len(llm.calls)) == (1, 1, 1)
    assert _queued(db_session) == ["sales_dev.crm.orders"]


def test_a_model_failure_is_retried_later(db_session):
    _table(db_session, DEV)
    _adopt(db_session, DEV)

    assert _drain(db_session, FakeLLM(fail=True))["retry"] == 1

    row = db_session.query(MetadataDescribeQueueModel).one()
    assert row.attempts == 1 and row.not_before > datetime.now(timezone.utc).replace(tzinfo=None)
    assert _row(db_session, DEV).comment is None
