"""Metadata Manager: Discover domain tags are labelled, and tags a table gets from its schema or catalog are shown."""
from datetime import datetime

import pytest

from app.db.metadata import MetadataObjectModel, MetadataObservedModel, MetadataTagModel
from app.services.metadata import authz, detail, domains, observed
from app.services.metadata.authz import BrowseScope
from app.services.metadata.types import Actor, ObjectKey
from tests.factories.discover_domain_factory import add_domain

ALICE = Actor(id="alice@example.com", email="alice@example.com", groups=["team_a"])
_TYPES = {"catalog": "catalog", "schema": "schema", "relation": "table", "column": "column"}


def _snap(db, name, column=None, *, tags=None, present=True):
    key = ObjectKey.parse(name, column)
    parent = key.parent()
    db.add(MetadataObservedModel(
        fqn_key=key.fqn_key, securable_type=_TYPES[key.level], catalog=key.catalog.lower(),
        schema_name=key.schema_name, object_name=key.object_name, column_name=key.column_name,
        parent_key=parent.fqn_key if parent else None, display_name=key.display,
        tags=dict(tags or {}), present=present, observed_at=datetime(2026, 1, 1),
    ))
    db.flush()


def test_domain_tags_list_published_domains_and_subdomains_with_their_parent(db_session):
    sc = add_domain(db_session, "Supply Chain")
    add_domain(db_session, "Supply Chain/Procurement", parent=sc)
    draft = add_domain(db_session, "Draft Domain", draft=True)
    # A subdomain whose parent isn't published has nowhere to show in Discover either.
    add_domain(db_session, "Draft Domain/Child", parent=draft)

    tags = {t.key: t for t in domains.domain_tags(db_session)}

    assert set(tags) == {"Supply Chain", "Supply Chain/Procurement"}
    assert tags["Supply Chain"].kind == "domain" and tags["Supply Chain"].parent_key is None
    sub = tags["Supply Chain/Procurement"]
    assert (sub.kind, sub.name, sub.parent_key) == ("subdomain", "Procurement", "Supply Chain")


def test_a_governed_subdomain_key_the_domain_list_lacks_still_reads_as_a_subdomain(db_session):
    add_domain(db_session, "Supply Chain")
    observed._set_state(db_session, observed.GOVERNED_TAGS_KEY, {"tags": {
        "Supply Chain/Procurement": [], "supply chain/planning": [], "Unknown/Child": [], "Supply Chain/a/b": [],
        "Supply Chain": [], "tier": ["gold"],
    }})

    tags = {t.key: (t.kind, t.name, t.parent_key) for t in domains.domain_tags(db_session)}

    assert tags == {
        "Supply Chain": ("domain", "Supply Chain", None),
        "Supply Chain/Procurement": ("subdomain", "Procurement", "Supply Chain"),
        "supply chain/planning": ("subdomain", "planning", "Supply Chain"),
    }


def test_domain_tags_are_empty_before_any_sync(db_session):
    assert domains.domain_tags(db_session) == []


def test_a_table_inherits_its_schemas_and_catalogs_tags_nearest_first(db_session):
    _snap(db_session, "cat", tags={"Plant Reliability": None, "owner": "catalog-team"})
    _snap(db_session, "cat.volta", tags={"Supply Chain": None, "owner": "schema-team"})
    _snap(db_session, "cat.volta.orders", tags={"Supply Chain/Procurement": None})

    got = domains.inherited_tags(db_session, ObjectKey.parse("cat.volta.orders"), ["Supply Chain/Procurement"])

    assert [(t.key, t.value, t.source, t.source_type) for t in got] == [
        ("owner", "schema-team", "cat.volta", "schema"),
        ("Supply Chain", None, "cat.volta", "schema"),
        ("Plant Reliability", None, "cat", "catalog"),
    ]


def test_keys_the_object_has_itself_and_missing_parents_are_not_inherited(db_session):
    _snap(db_session, "cat", tags={"Finance": None}, present=False)
    _snap(db_session, "cat.sales", tags={"Supply Chain": None, "tier": "gold"})

    got = domains.inherited_tags(db_session, ObjectKey.parse("cat.sales.t"), ["tier"])

    assert [t.key for t in got] == ["Supply Chain"]


def test_catalogs_and_columns_inherit_nothing_and_schemas_inherit_from_the_catalog(db_session):
    _snap(db_session, "cat", tags={"Finance": None})
    _snap(db_session, "cat.s", tags={"x": "1"})

    assert domains.inherited_tags(db_session, ObjectKey.parse("cat"), []) == []
    assert domains.inherited_tags(db_session, ObjectKey.parse("cat.s.t", "c"), []) == []
    assert [(t.key, t.source_type) for t in domains.inherited_tags(db_session, ObjectKey.parse("cat.s"), [])] == [
        ("Finance", "catalog"),
    ]


@pytest.fixture
def full_browse(monkeypatch):
    monkeypatch.setattr(authz, "browse_scope", lambda db, actor, editable=None: BrowseScope(level="full"))
    monkeypatch.setattr(authz, "owner_groups", lambda db, key: ([], None))
    monkeypatch.setattr(authz, "is_editable", lambda db, actor, key: (True, []))


def test_object_detail_carries_inherited_tags_but_not_ones_saved_on_the_object(db_session, full_browse):
    _snap(db_session, "cat.volta", tags={"Plant Reliability": None, "domain": "ops"})
    _snap(db_session, "cat.volta.line_status", tags={})
    # Saved here (desired) but not yet in Unity Catalog: still the object's own key.
    db_session.add(MetadataObjectModel(
        id="obj-1", fqn_key="cat.volta.line_status", securable_type="table", catalog="cat",
        schema_name="volta", object_name="line_status", parent_key="cat.volta",
        display_name="cat.volta.line_status", status="active", object_state="exists",
        updated_at=datetime(2026, 1, 1),
    ))
    db_session.add(MetadataTagModel(object_id="obj-1", key="domain", value="sales"))
    db_session.flush()

    got = detail.object_detail(db_session, ALICE, "cat.volta.line_status")

    assert [(t.key, t.value, t.source) for t in got.inherited_tags] == [("Plant Reliability", None, "cat.volta")]
