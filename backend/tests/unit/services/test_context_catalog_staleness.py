"""Context Catalog document owners, staleness and Teams reminder selection."""
from datetime import datetime, timedelta

import pytest

from app.core import config as cfg
from app.db.context_catalog import ContextDocumentModel
from app.providers.notifications import teams
from app.services import context_catalog_staleness as staleness
from app.services.context_catalog_service import ContextCatalogService as Svc

NOW = datetime(2026, 10, 26, 12, 0, 0)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(cfg.settings, "CONTEXT_CATALOG_STALE_AFTER_DAYS", 90)
    monkeypatch.setattr(cfg.settings, "CONTEXT_CATALOG_STALE_RENOTIFY_DAYS", 7)
    monkeypatch.setattr(cfg.settings, "CONTEXT_CATALOG_TEAMS_WEBHOOK_URL", "https://hook.example/wf")
    monkeypatch.setattr(cfg.settings, "APP_BASE_URL", "https://app.example/")


@pytest.fixture
def posted(monkeypatch):
    """Capture Teams posts instead of sending them."""
    calls = []

    def fake_post(url, message, **_):
        calls.append((url, message))
        return teams.PostResult(ok=True, status_code=202)

    monkeypatch.setattr(teams, "post_message", fake_post)
    return calls


def _doc(db, domain, title, *, age_days, status="published", owner=None, reviewed_days=None):
    doc = Svc.create_document(db, domain_id=domain.id, title=title, body_markdown="body", status=status,
                              owner=owner)
    doc.content_updated_at = NOW - timedelta(days=age_days)
    doc.last_reviewed_at = NOW - timedelta(days=reviewed_days) if reviewed_days is not None else None
    doc.owner = owner
    db.commit()
    return doc


def _ids(docs):
    return {d.id for d in docs}


def test_only_published_docs_past_the_threshold_are_stale(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    old = _doc(db_session, domain, "Old", age_days=120)
    fresh = _doc(db_session, domain, "Fresh", age_days=10)
    _doc(db_session, domain, "Old draft", age_days=400, status="draft")

    stale = staleness.find_stale_documents(db_session, now=NOW)

    assert _ids(stale) == {old.id}
    assert stale[0].age_days == 120
    assert stale[0].url == (
        f"https://app.example/governance/context-catalog?domain={domain.id}&doc={old.id}"
    )
    assert not staleness.is_stale(fresh, now=NOW)


def test_a_recent_review_counts_as_activity(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    reviewed = _doc(db_session, domain, "Reviewed", age_days=200, reviewed_days=5)
    assert staleness.find_stale_documents(db_session, now=NOW) == []
    assert staleness.last_activity_at(reviewed) == NOW - timedelta(days=5)


def test_mark_reviewed_restarts_the_clock_without_touching_content(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Old", age_days=120)
    doc.stale_notified_at = NOW - timedelta(days=1)
    db_session.commit()
    content_ts = doc.content_updated_at

    staleness.mark_reviewed(db_session, doc.id, "reviewer@corp.com")

    refreshed = db_session.get(ContextDocumentModel, doc.id)
    assert refreshed.content_updated_at == content_ts
    assert refreshed.last_reviewed_by == "reviewer@corp.com"
    assert refreshed.stale_notified_at is None
    assert not staleness.is_stale(refreshed)


def test_retrieval_usage_does_not_move_updated_or_content_timestamps(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = Svc.create_document(db_session, domain_id=domain.id, title="Lakehouse",
                              body_markdown="The lakehouse architecture.")
    old = NOW - timedelta(days=200)
    doc.updated_at = old
    doc.content_updated_at = old
    db_session.commit()

    Svc.search(db_session, "lakehouse", track_usage=True)
    db_session.expire_all()

    refreshed = db_session.get(ContextDocumentModel, doc.id)
    assert refreshed.retrieval_count == 1
    assert refreshed.updated_at == old
    assert refreshed.content_updated_at == old


def test_content_edits_move_content_updated_at_but_owner_edits_do_not(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Doc", age_days=120)
    doc.stale_notified_at = NOW
    db_session.commit()
    old = doc.content_updated_at

    Svc.update_document(db_session, doc.id, owner="New.Owner@Corp.com", status="published")
    refreshed = db_session.get(ContextDocumentModel, doc.id)
    assert refreshed.content_updated_at == old
    assert refreshed.owner == "new.owner@corp.com"

    Svc.update_document(db_session, doc.id, body_markdown="rewritten")
    refreshed = db_session.get(ContextDocumentModel, doc.id)
    assert refreshed.content_updated_at > old
    assert refreshed.stale_notified_at is None

    Svc.update_document(db_session, doc.id, owner="")
    assert db_session.get(ContextDocumentModel, doc.id).owner is None


def test_owner_defaults_to_creator_and_round_trips_through_a_bundle(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = Svc.create_document(db_session, domain_id=domain.id, title="Doc", created_by="Creator@Corp.com")
    assert doc.owner == "creator@corp.com"
    Svc.update_document(db_session, doc.id, owner="owner@corp.com")

    bundle = Svc.export_bundle(db_session)
    exported = bundle["domains"][0]["documents"][0]
    assert exported["owner"] == "owner@corp.com"

    # Re-import over a doc whose owner changed locally: the bundle owner wins.
    Svc.update_document(db_session, doc.id, owner="someone.else@corp.com")
    Svc.import_bundle(db_session, bundle)
    assert db_session.get(ContextDocumentModel, doc.id).owner == "owner@corp.com"

    # A bundle without an owner leaves the local owner alone.
    exported.pop("owner")
    Svc.import_bundle(db_session, bundle)
    assert db_session.get(ContextDocumentModel, doc.id).owner == "owner@corp.com"


def test_owner_falls_back_to_the_domain_primary_owner_then_none(db_session):
    owned_domain = Svc.create_domain(db_session, name="Owned", primary_owner="Lead@Corp.com")
    named_domain = Svc.create_domain(db_session, name="Named", primary_owner="Platform Team")
    bare_domain = Svc.create_domain(db_session, name="Bare")
    own = _doc(db_session, owned_domain, "Has owner", age_days=100, owner="writer@corp.com")
    inherit = _doc(db_session, owned_domain, "Inherits", age_days=100)
    named = _doc(db_session, named_domain, "Named owner", age_days=100)
    orphan = _doc(db_session, bare_domain, "Orphan", age_days=100)

    stale = {d.id: d for d in staleness.find_stale_documents(db_session, now=NOW)}
    assert (stale[own.id].owner, stale[own.id].owner_source) == ("writer@corp.com", "document")
    assert (stale[inherit.id].owner, stale[inherit.id].owner_source) == ("lead@corp.com", "domain")
    assert stale[named.id].owner == "Platform Team"
    assert (stale[orphan.id].owner, stale[orphan.id].owner_source) == (None, None)

    groups = staleness.group_by_owner(list(stale.values()))
    # Mentionable owners first, then names that can't be mentioned, then no owner.
    assert [g.owner for g in groups] == ["lead@corp.com", "writer@corp.com", "Platform Team", None]
    assert groups[0].mention.id == "lead@corp.com"
    assert groups[2].mention is None and groups[3].mention is None


def test_reminders_respect_the_renotify_interval(db_session, posted):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Old", age_days=120, owner="owner@corp.com")

    first = staleness.run_stale_reminders(db_session, now=NOW)
    assert first["status"] == "sent"
    assert first["notified_documents"] == 1 and len(posted) == 1
    assert db_session.get(ContextDocumentModel, doc.id).stale_notified_at == NOW

    again = staleness.run_stale_reminders(db_session, now=NOW + timedelta(days=3))
    assert again["status"] == "nothing_due"
    assert again["skipped_recently_notified"] == 1
    assert len(posted) == 1

    later = staleness.run_stale_reminders(db_session, now=NOW + timedelta(days=8))
    assert later["status"] == "sent" and len(posted) == 2


def test_failed_post_leaves_documents_due(db_session, monkeypatch):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Old", age_days=120, owner="owner@corp.com")
    monkeypatch.setattr(teams, "post_message",
                        lambda url, message, **_: teams.PostResult(ok=False, status_code=400, error="HTTP 400"))

    report = staleness.run_stale_reminders(db_session, now=NOW)

    assert report["status"] == "failed" and report["errors"] == ["HTTP 400"]
    assert db_session.get(ContextDocumentModel, doc.id).stale_notified_at is None


def test_reminders_need_a_webhook(db_session, monkeypatch, posted):
    monkeypatch.setattr(cfg.settings, "CONTEXT_CATALOG_TEAMS_WEBHOOK_URL", "")
    monkeypatch.setattr(cfg.settings, "CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_SCOPE", "")
    domain = Svc.create_domain(db_session, name="Ops")
    _doc(db_session, domain, "Old", age_days=120)

    assert staleness.run_stale_reminders(db_session, now=NOW)["status"] == "not_configured"
    assert posted == []


def test_document_payload_carries_owner_and_freshness(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Old", age_days=120, owner="owner@corp.com")
    data = Svc.document_to_dict(doc, include_body=False)
    assert data["owner"] == "owner@corp.com"
    assert data["is_stale"] is True
    assert data["stale_after_days"] == 90
    assert data["content_updated_at"] == doc.content_updated_at.isoformat()


# ---------------------------------------------------------------------------
# "Needs review": stale or never marked reviewed, catalog-wide
# ---------------------------------------------------------------------------

def test_needs_review_covers_stale_and_never_reviewed_published_docs(db_session):
    ops = Svc.create_domain(db_session, name="Ops")
    finance = Svc.create_domain(db_session, name="Finance")
    stale = _doc(db_session, ops, "Old", age_days=120, reviewed_days=100)
    never = _doc(db_session, finance, "New, never reviewed", age_days=3)
    stale_and_never = _doc(db_session, finance, "Old, never reviewed", age_days=200)
    _doc(db_session, ops, "Reviewed recently", age_days=200, reviewed_days=5)
    _doc(db_session, ops, "Draft", age_days=400, status="draft")

    queue = staleness.documents_needing_review(db_session, now=NOW)

    assert queue["stale_after_days"] == 90
    assert {(d["id"], d["domain_id"], d["reason"]) for d in queue["documents"]} == {
        (stale.id, ops.id, "stale"),
        (never.id, finance.id, "never_reviewed"),
        # Stale wins when both apply.
        (stale_and_never.id, finance.id, "stale"),
    }


def test_marking_reviewed_takes_a_document_out_of_needs_review(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Old", age_days=120)
    assert staleness.review_reason(doc, now=NOW) == "stale"

    staleness.mark_reviewed(db_session, doc.id, "reviewer@corp.com")

    assert staleness.review_reason(doc) is None
    assert staleness.documents_needing_review(db_session)["documents"] == []


def test_document_payload_carries_the_review_reason(db_session):
    domain = Svc.create_domain(db_session, name="Ops")
    never = _doc(db_session, domain, "Fresh", age_days=1)
    draft = _doc(db_session, domain, "Draft", age_days=1, status="draft")
    assert Svc.document_to_dict(never, include_body=False)["review_reason"] == "never_reviewed"
    assert Svc.document_to_dict(draft, include_body=False)["review_reason"] is None


def test_review_queue_endpoint_needs_the_manage_capability(db_session, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import deps
    from app.api.v1 import context_catalog as catalog_api
    from app.api.v1 import context_catalog_staleness as staleness_api
    from app.db.session import get_db
    from app.models.user import User

    monkeypatch.setattr(catalog_api, "is_feature_enabled", lambda _name: True)
    admin = User(id="a@corp.com", email="a@corp.com", full_name="Ad Min", roles=["Platform Admin"],
                 entitlements=[], is_active=True)
    plain = User(id="u@corp.com", email="u@corp.com", full_name="Us Er", roles=["User"],
                 entitlements=[], is_active=True)
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Never reviewed", age_days=1)

    app = FastAPI()
    app.include_router(staleness_api.router, prefix="/context")
    app.dependency_overrides[get_db] = lambda: db_session
    current = {"user": admin}
    app.dependency_overrides[deps.get_current_user] = lambda: current["user"]
    client = TestClient(app)

    response = client.get("/context/review-queue")
    assert response.status_code == 200
    assert response.json()["documents"] == [{"id": doc.id, "domain_id": domain.id, "reason": "never_reviewed"}]

    current["user"] = plain
    assert client.get("/context/review-queue").status_code == 403


def test_assigned_to_me_uses_the_document_owner_else_the_domain_primary_owner(db_session):
    mine = Svc.create_domain(db_session, name="Mine", primary_owner="Me@Corp.com")
    theirs = Svc.create_domain(db_session, name="Theirs", primary_owner="them@corp.com")
    own_doc = _doc(db_session, theirs, "Owned by me", age_days=1, owner="me@corp.com")
    inherited = _doc(db_session, mine, "Inherits domain owner", age_days=1)
    draft = _doc(db_session, mine, "Draft counts too", age_days=1, status="draft")
    _doc(db_session, mine, "Someone else's doc in my domain", age_days=1, owner="them@corp.com")
    _doc(db_session, theirs, "Their domain, no owner", age_days=1)

    assigned = staleness.documents_assigned_to(db_session, " ME@corp.com ")

    assert assigned["email"] == "me@corp.com"
    assert {(d["id"], d["domain_id"], d["owner_source"]) for d in assigned["documents"]} == {
        (own_doc.id, theirs.id, "document"),
        (inherited.id, mine.id, "domain"),
        (draft.id, mine.id, "domain"),
    }
    assert staleness.documents_assigned_to(db_session, None) == {"email": None, "documents": []}


def test_assigned_to_me_endpoint_is_open_to_any_signed_in_user(db_session, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import deps
    from app.api.v1 import context_catalog as catalog_api
    from app.api.v1 import context_catalog_staleness as staleness_api
    from app.db.session import get_db
    from app.models.user import User

    monkeypatch.setattr(catalog_api, "is_feature_enabled", lambda _name: True)
    plain = User(id="u@corp.com", email="u@corp.com", full_name="Us Er", roles=["User"],
                 entitlements=[], is_active=True)
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Mine", age_days=1, owner="u@corp.com")

    app = FastAPI()
    app.include_router(staleness_api.router, prefix="/context")
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[deps.get_current_user] = lambda: plain
    response = TestClient(app).get("/context/assigned-to-me")

    assert response.status_code == 200
    assert response.json() == {
        "email": "u@corp.com",
        "documents": [{"id": doc.id, "domain_id": domain.id, "owner_source": "document"}],
    }


def _card_text(message):
    return " ".join(
        block.get("text", "") for block in message["attachments"][0]["content"]["body"]
    )


def test_request_all_covers_stale_and_never_reviewed_but_not_reviewed_or_drafts(db_session, posted):
    domain = Svc.create_domain(db_session, name="Ops")
    stale = _doc(db_session, domain, "Stale", age_days=120, reviewed_days=100, owner="a@corp.com")
    never = _doc(db_session, domain, "Never", age_days=2, owner="a@corp.com")
    _doc(db_session, domain, "Fresh and reviewed", age_days=2, reviewed_days=1, owner="a@corp.com")
    _doc(db_session, domain, "Draft", age_days=400, status="draft", owner="a@corp.com")

    report = staleness.request_reviews(db_session, now=NOW)

    assert report["trigger"] == "request_all" and report["status"] == "sent"
    assert report["notified_documents"] == 2 and len(posted) == 1
    text = _card_text(posted[0][1])
    assert "A catalog admin asked you" in text
    assert "never reviewed" in text and "100 days" in text
    for doc in (stale, never):
        assert db_session.get(ContextDocumentModel, doc.id).stale_notified_at == NOW


def test_request_all_skips_recently_reminded_documents(db_session, posted):
    domain = Svc.create_domain(db_session, name="Ops")
    _doc(db_session, domain, "Never", age_days=2, owner="a@corp.com")

    assert staleness.request_reviews(db_session, now=NOW)["notified_documents"] == 1
    again = staleness.request_reviews(db_session, now=NOW + timedelta(days=1))
    assert again["status"] == "nothing_due" and again["skipped_recently_notified"] == 1
    assert len(posted) == 1


def test_scheduled_reminders_still_ignore_never_reviewed_documents(db_session, posted):
    domain = Svc.create_domain(db_session, name="Ops")
    _doc(db_session, domain, "Never", age_days=2, owner="a@corp.com")

    assert staleness.run_stale_reminders(db_session, now=NOW)["status"] == "nothing_due"
    assert posted == []


def test_requesting_one_document_ignores_its_state_and_the_renotify_window(db_session, posted):
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Fresh", age_days=2, reviewed_days=1, owner="a@corp.com")
    doc.stale_notified_at = NOW - timedelta(hours=1)
    db_session.commit()

    report = staleness.request_reviews(db_session, document_ids=[doc.id], now=NOW)

    assert report["trigger"] == "request" and report["notified_documents"] == 1
    assert "update requested" in _card_text(posted[0][1])


def test_request_review_endpoint(db_session, monkeypatch, posted):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import deps
    from app.api.v1 import context_catalog as catalog_api
    from app.api.v1 import context_catalog_staleness as staleness_api
    from app.db.session import get_db
    from app.models.user import User

    monkeypatch.setattr(catalog_api, "is_feature_enabled", lambda _name: True)
    admin = User(id="a@corp.com", email="a@corp.com", full_name="Ad Min", roles=["Platform Admin"],
                 entitlements=[], is_active=True)
    plain = User(id="u@corp.com", email="u@corp.com", full_name="Us Er", roles=["User"],
                 entitlements=[], is_active=True)
    domain = Svc.create_domain(db_session, name="Ops")
    doc = _doc(db_session, domain, "Never reviewed", age_days=1, owner="o@corp.com")

    app = FastAPI()
    app.include_router(staleness_api.router, prefix="/context")
    app.dependency_overrides[get_db] = lambda: db_session
    current = {"user": plain}
    app.dependency_overrides[deps.get_current_user] = lambda: current["user"]
    client = TestClient(app)

    assert client.post("/context/staleness/request-review").status_code == 403

    current["user"] = admin
    status = client.get("/context/staleness").json()
    assert status["needs_review_count"] == 1 and status["needs_review_due"] == 1

    assert client.post("/context/staleness/request-review", json={"document_ids": ["nope"]}).status_code == 404
    assert client.post("/context/staleness/request-review", json={"document_ids": []}).status_code == 422

    one = client.post("/context/staleness/request-review", json={"document_ids": [doc.id]})
    assert one.status_code == 200 and one.json()["notified_documents"] == 1

    # Reminded just now, so the catalog-wide request skips it.
    everything = client.post("/context/staleness/request-review")
    assert everything.status_code == 200
    assert everything.json()["status"] == "nothing_due"
    assert len(posted) == 1
