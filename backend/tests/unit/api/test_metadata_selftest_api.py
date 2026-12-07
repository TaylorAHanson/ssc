"""The self-test API: hidden unless both features are on, Super Admins only, never a principal."""
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.db  # noqa: F401  (registers every model on Base.metadata)
from app.api import deps
from app.api.v1 import metadata_selftest as api_mod
from app.core.config import _yaml_config
from app.db.base import Base
from app.db.session import get_db
from app.models.user import User
from app.services.metadata import authz
from app.services.metadata.selftest import runner
from app.services.metadata.types import Actor

BASE = "/api/v1/metadata/selftest"


def _user(email, roles=(), actor_type="user"):
    return User(id=email, email=email, full_name=email, roles=list(roles), entitlements=[email],
                actor_type=actor_type, application_id=email if actor_type == "service_principal" else None)


ADMIN = _user("admin@example.com", roles=["Super Admin"])
GOV = _user("gov@example.com", roles=["Governance Admin"])
APP = _user("app@example.com", roles=["Application Admin"])
PIPELINE = _user("8c1f6a2e-1234-4cde-9abc-0123456789ab", actor_type="service_principal")
USERS = {u.email: u for u in (ADMIN, GOV, APP, PIPELINE)}


@pytest.fixture(autouse=True)
def _features(monkeypatch):
    features = _yaml_config.setdefault("features", {})
    monkeypatch.setitem(features, "metadata_v2", True)
    monkeypatch.setitem(features, "metadata_self_test", True)
    monkeypatch.setattr(authz, "actor_from_user", lambda db, user: Actor(id=user.email, is_admin=True))


@pytest.fixture
def api():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    application = FastAPI()
    application.include_router(api_mod.router, prefix=BASE)
    application.dependency_overrides[get_db] = lambda: db

    def current_user(request: Request) -> User:
        return USERS[request.headers["x-test-user"]]

    application.dependency_overrides[deps.get_current_user_or_principal] = current_user
    clients = []

    def client_for(user):
        client = TestClient(application, headers={"x-test-user": user.email})
        clients.append(client)
        return client

    yield client_for
    for c in clients:
        c.close()
    db.close()
    engine.dispose()


def test_hidden_when_the_self_test_feature_is_off(api, monkeypatch):
    monkeypatch.setitem(_yaml_config["features"], "metadata_self_test", False)
    assert api(ADMIN).get(f"{BASE}/runs").status_code == 404


def test_hidden_when_the_metadata_manager_is_off(api, monkeypatch):
    monkeypatch.setitem(_yaml_config["features"], "metadata_v2", False)
    assert api(ADMIN).get(f"{BASE}/runs").status_code == 404


@pytest.mark.parametrize("user", [GOV, APP, PIPELINE])
def test_only_super_admins_may_see_or_start_it(api, user, monkeypatch):
    started = []
    monkeypatch.setattr(runner, "start", lambda *a, **k: started.append(k))
    client = api(user)
    assert client.get(f"{BASE}/runs").status_code == 403
    assert client.post(f"{BASE}/runs", json={"schema_name": "sales_dev.bronze"}).status_code == 403
    assert started == []


def test_a_super_admin_lists_runs(api):
    response = api(ADMIN).get(f"{BASE}/runs")
    assert response.status_code == 200 and response.json() == []


def test_a_second_run_is_refused_while_one_is_running(api, monkeypatch):
    def busy(*a, **k):
        raise runner.SelfTestBusy("A self-test is already running. Wait for it to finish.")

    monkeypatch.setattr(runner, "start", busy)
    response = api(ADMIN).post(f"{BASE}/runs", json={"schema_name": "sales_dev.bronze"})
    assert response.status_code == 409


def test_a_bad_schema_name_is_refused_before_anything_runs(api, monkeypatch):
    spawned = []
    monkeypatch.setattr(runner, "_spawn", lambda *a: spawned.append(a))
    response = api(ADMIN).post(f"{BASE}/runs", json={"schema_name": "sales_dev"})
    assert response.status_code == 400 and spawned == []
