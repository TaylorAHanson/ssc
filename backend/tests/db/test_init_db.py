"""Role mapping seeding: only the app owner, as Super Admin; the old placeholder seeds are removed once."""
import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import init_db as seed
from app.db.app_setting import AppSettingModel
from app.db.role_mapping import RoleMappingModel

OWNER = "owner@example.org"


@pytest.fixture
def clean(db_session: Session, monkeypatch):
    db_session.query(RoleMappingModel).delete()
    db_session.query(AppSettingModel).filter(AppSettingModel.key == seed.SEED_MARKER_KEY).delete()
    db_session.commit()
    monkeypatch.setattr(seed, "resolve_app_owner", lambda: OWNER)
    return db_session


def _mappings(db):
    return sorted((r.external_role, r.internal_role) for r in db.query(RoleMappingModel))


def test_a_fresh_database_gets_only_the_owner_as_super_admin(clean):
    seed.init_db(clean)
    assert _mappings(clean) == [(OWNER, "Super Admin")]


def test_the_old_placeholder_seeds_are_removed_once_and_other_mappings_kept(clean):
    for external, internal in seed.LEGACY_SEEDS:
        clean.add(RoleMappingModel(external_role=external, internal_role=internal))
    clean.add(RoleMappingModel(external_role="data-stewards", internal_role="Governance Admin"))
    clean.commit()

    seed.init_db(clean)
    assert _mappings(clean) == [("data-stewards", "Governance Admin"), (OWNER, "Super Admin")]

    # An admin re-adding one of the old names later keeps it.
    clean.add(RoleMappingModel(external_role="users", internal_role="User"))
    clean.commit()
    seed.init_db(clean)
    assert ("users", "User") in _mappings(clean)


def test_a_deleted_owner_mapping_stays_deleted_while_another_super_admin_exists(clean):
    seed.init_db(clean)
    clean.query(RoleMappingModel).delete()
    clean.add(RoleMappingModel(external_role="someone@example.org", internal_role="Super Admin"))
    clean.commit()

    seed.init_db(clean)
    assert _mappings(clean) == [("someone@example.org", "Super Admin")]


def test_the_owner_is_restored_when_no_super_admin_is_left(clean):
    seed.init_db(clean)
    clean.query(RoleMappingModel).delete()
    clean.commit()

    seed.init_db(clean)
    assert _mappings(clean) == [(OWNER, "Super Admin")]


def test_with_no_owner_known_nothing_is_removed(clean, monkeypatch):
    monkeypatch.setattr(seed, "resolve_app_owner", lambda: None)
    clean.add(RoleMappingModel(external_role="admin@example.com", internal_role="Super Admin"))
    clean.commit()

    seed.init_db(clean)
    assert _mappings(clean) == [("admin@example.com", "Super Admin")]
    assert clean.query(AppSettingModel).filter(AppSettingModel.key == seed.SEED_MARKER_KEY).first() is None


def test_running_twice_adds_nothing(clean):
    seed.init_db(clean)
    seed.init_db(clean)
    assert _mappings(clean) == [(OWNER, "Super Admin")]


def test_the_owner_comes_from_the_override_then_the_app_creator(monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_EMAIL", "me@example.org")
    monkeypatch.setattr(seed, "_app_creator", lambda: "creator@example.org")
    assert seed.resolve_app_owner() == "me@example.org"
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_EMAIL", None)
    assert seed.resolve_app_owner() == "creator@example.org"
