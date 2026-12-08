"""Roles & Access: the capability grid, the current user's capabilities and who may edit mappings."""
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.v1 import roles as roles_api
from app.core import capabilities
import app.db  # noqa: F401  (registers every model on Base.metadata)
from app.db.base import Base
from app.db.role_mapping import RoleMappingModel
from app.db.session import get_db
from app.models.user import User


def _user(email, roles):
    return User(id=email, email=email, full_name=email, roles=list(roles), is_active=True)


SUPER = _user("super@example.com", ["Super Admin"])
APP = _user("app@example.com", ["Application Admin"])
GOV = _user("gov@example.com", ["Governance Admin"])
OPS = _user("ops@example.com", ["Ops Admin"])
USERS = {u.email: u for u in (SUPER, APP, GOV, OPS)}


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    session.add_all([
        RoleMappingModel(external_role="owners", internal_role="Super Admin"),
        RoleMappingModel(external_role="app-team", internal_role="Platform Admin"),
        RoleMappingModel(external_role="ops-team", internal_role="Ops Admin"),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _current_user(request: Request) -> User:
    return USERS[request.headers["x-test-user"]]


def _client(db, user):
    app = FastAPI()
    app.include_router(roles_api.router, prefix="/roles")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = _current_user
    return TestClient(app, headers={"x-test-user": user.email})


def test_me_lists_the_callers_capabilities(db):
    body = _client(db, OPS).get("/roles/me").json()
    assert body["capabilities"] == capabilities.capabilities_for(["Ops Admin"])
    assert "requests.view_all" in body["capabilities"]


def test_grid_lists_every_role_and_capability(db):
    res = _client(db, APP).get("/roles/capabilities")
    assert res.status_code == 200
    grid = res.json()

    assert [r["label"] for r in grid["roles"]] == list(capabilities.ROLE_LABELS)
    mapped = {r["label"]: r["mapped_identities"] for r in grid["roles"]}
    assert mapped["Application Admin"] == ["app-team"]
    assert mapped["Super Admin"] == ["owners"]
    assert mapped["Ops Admin"] == ["ops-team"]
    assert [c["id"] for c in grid["capabilities"]] == [c.id for c in capabilities.all_capabilities()]
    allow = next(c for c in grid["capabilities"] if c["id"] == "allowlist.manage")
    assert allow["roles"] == ["Super Admin", "Governance Admin"]
    # Approval steps addressed to a role go to that role, not to Super Admin.
    steps = {c["id"]: c["roles"] for c in grid["capabilities"] if c["id"].startswith("approvals.")}
    assert steps == {
        "approvals.application": ["Application Admin"],
        "approvals.governance": ["Governance Admin"],
        "approvals.security": ["Security Admin"],
        "approvals.break_glass": ["Super Admin"],
    }
    viewer = next(c for c in grid["capabilities"] if c["id"] == "access_rules.view")
    assert viewer["also_from_setting"]["key"] == "RBAC_VIEWER_ROLES"
    assert grid["can_manage_roles"] is False


def test_super_admin_may_manage_roles(db):
    assert _client(db, SUPER).get("/roles/capabilities").json()["can_manage_roles"] is True


@pytest.mark.parametrize("user", [GOV, OPS], ids=lambda u: u.roles[0])
def test_grid_and_mappings_need_roles_view(db, user):
    client = _client(db, user)
    assert client.get("/roles/capabilities").status_code == 403
    assert client.get("/roles/mapping").status_code == 403


def test_application_admin_reads_but_cannot_change_mappings(db):
    client = _client(db, APP)
    assert client.get("/roles/mapping").status_code == 200
    res = client.post("/roles/mapping", json={"external_role": "x", "internal_role": "Super Admin"})
    assert res.status_code == 403
    assert "Manage role mappings" in res.json()["detail"]


def test_super_admin_creates_mappings_with_canonical_role_names(db):
    res = _client(db, SUPER).post("/roles/mapping", json={"external_role": " new-team ", "internal_role": "platform_admin"})
    assert res.status_code == 200, res.text
    assert (res.json()["external_role"], res.json()["internal_role"]) == ("new-team", "Application Admin")


# --- editing the grid -----------------------------------------------------------------


def _cap(grid, capability_id):
    return next(c for c in grid["capabilities"] if c["id"] == capability_id)


def test_grid_reports_defaults_and_locked_rows(db):
    grid = _client(db, SUPER).get("/roles/capabilities").json()
    assert grid["editable_roles"] == list(capabilities.ROLE_LABELS[1:])
    allow = _cap(grid, "allowlist.manage")
    assert allow["default_roles"] == allow["roles"] == ["Super Admin", "Governance Admin"]
    assert allow["customized"] is False and allow["locked_reason"] is None
    assert _cap(grid, "approvals.break_glass")["locked_reason"]
    assert _cap(grid, "platform.probe")["locked_reason"]
    assert grid["recent_changes"] == []


def test_super_admin_edits_a_row_and_everything_follows(db):
    client = _client(db, SUPER)
    res = client.put("/roles/capabilities", json={"capabilities": {"requests.view_all": ["Application Admin"]}})
    assert res.status_code == 200, res.text
    row = _cap(res.json(), "requests.view_all")
    assert row["roles"] == ["Super Admin", "Application Admin"]
    assert row["default_roles"] == ["Super Admin", "Application Admin", "Ops Admin"]
    assert row["customized"] is True
    change = res.json()["recent_changes"][0]
    assert (change["capability_id"], change["changed_by"], change["action"]) == (
        "requests.view_all", "super@example.com", "set",
    )
    # /roles/me (which drives the UI) and server-side checks honour it.
    assert "requests.view_all" not in _client(db, OPS).get("/roles/me").json()["capabilities"]
    assert not OPS.can("requests.view_all")


def test_granting_roles_view_opens_the_grid(db):
    _client(db, SUPER).put(
        "/roles/capabilities", json={"capabilities": {"roles.view": ["Application Admin", "Ops Admin"]}},
    )
    assert _client(db, OPS).get("/roles/capabilities").status_code == 200


def test_reset_one_and_all(db):
    client = _client(db, SUPER)
    client.put("/roles/capabilities", json={"capabilities": {
        "requests.view_all": ["Application Admin"], "feedback.manage": ["Ops Admin"],
    }})
    grid = client.post("/roles/capabilities/reset", json={"capability_ids": ["feedback.manage"]}).json()
    assert _cap(grid, "feedback.manage")["customized"] is False
    assert _cap(grid, "requests.view_all")["customized"] is True
    grid = client.post("/roles/capabilities/reset", json={}).json()
    assert not any(c["customized"] for c in grid["capabilities"])
    assert [c["action"] for c in grid["recent_changes"][:2]] == ["reset", "reset"]


def test_only_role_managers_edit_the_grid(db):
    client = _client(db, APP)
    assert client.put("/roles/capabilities", json={"capabilities": {"ops.health": []}}).status_code == 403
    assert client.post("/roles/capabilities/reset", json={}).status_code == 403


@pytest.mark.parametrize("changes, message", [
    ({"approvals.break_glass": ["Application Admin"]}, "can't be edited"),
    ({"roles.manage": ["User"]}, "everyone signed in"),
    ({"roles.manage": ["Governance Admin"]}, "must also be able to view"),
    ({"ops.health": ["Nobody Role"]}, "Unknown role"),
])
def test_refused_edits_say_why(db, changes, message):
    res = _client(db, SUPER).put("/roles/capabilities", json={"capabilities": changes})
    assert res.status_code == 422
    assert message in res.json()["detail"]
    assert not any(c["customized"] for c in _client(db, SUPER).get("/roles/capabilities").json()["capabilities"])


def test_last_super_admin_mapping_cannot_be_deleted(db):
    client = _client(db, SUPER)
    owners = db.query(RoleMappingModel).filter(RoleMappingModel.external_role == "owners").one()
    res = client.delete(f"/roles/mapping/{owners.id}")
    assert res.status_code == 422
    assert "last mapping" in res.json()["detail"]
    ops = db.query(RoleMappingModel).filter(RoleMappingModel.external_role == "ops-team").one()
    assert client.delete(f"/roles/mapping/{ops.id}").status_code == 204
