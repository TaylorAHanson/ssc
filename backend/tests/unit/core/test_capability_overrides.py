"""Grid edits: overrides on top of the in-code capability defaults, their guards and history."""
import pytest

from app.core import capabilities as caps
from app.core import capability_overrides as co
from app.core.config import settings
from app.db.role_capability import RoleCapabilityChangeModel, RoleCapabilityOverrideModel
from app.db.role_mapping import RoleMappingModel
from app.models.user import User

APP = caps.APPLICATION_ADMIN
GOV = caps.GOVERNANCE_ADMIN
OPS = caps.OPS_ADMIN
SUPER_ROLES = [caps.SUPER_ADMIN]


@pytest.fixture
def db(db_session):
    db_session.add(RoleMappingModel(external_role="owners", internal_role="Super Admin"))
    db_session.add(RoleMappingModel(external_role="app-team", internal_role="Application Admin"))
    db_session.commit()
    return db_session


def _save(db, changes, roles=SUPER_ROLES, email="super@example.com"):
    return co.save(db, changes, actor_email=email, actor_roles=roles)


# --- applying overrides -------------------------------------------------------------


def test_grant_and_revoke_change_every_check():
    caps.set_overrides({"allowlist.manage": ([OPS], [GOV])})

    assert caps.has_capability([OPS], "allowlist.manage")
    assert not caps.has_capability([GOV], "allowlist.manage")
    assert caps.roles_for("allowlist.manage") == [OPS]
    assert "allowlist.manage" in caps.capabilities_for([OPS])
    assert User(id="o", email="o", full_name="o", roles=[OPS]).can("allowlist.manage")
    assert "Ops Admin" in caps.denied_detail("allowlist.manage")
    # The default is untouched.
    assert caps.default_roles("allowlist.manage") == [GOV]


def test_super_admin_holds_everything_whatever_the_overrides():
    """Every capability Super Admin holds implicitly survives any override; approval steps addressed to
    another role aren't among them (only break-glass, when switched on, lets it act on those)."""
    caps.set_overrides({c.id: ((), caps.default_roles(c.id)) for c in caps.all_capabilities()})
    held = caps.capabilities_for(SUPER_ROLES)
    assert held == [c.id for c in caps.all_capabilities() if caps.super_admin_holds(c.id)]
    assert "approvals.application" not in held and "roles.manage" in held


def test_locked_groups_and_unknown_entries_are_ignored():
    caps.set_overrides({
        "approvals.break_glass": ([APP], ()),
        "platform.probe": ((), [OPS]),
        "nope": ([APP], ()),
        "settings.manage": (["Custom Role", caps.SUPER_ADMIN], ()),
    })
    assert caps.current_overrides() == {}
    assert not caps.has_capability([APP], "approvals.break_glass")
    assert caps.has_capability([OPS], "platform.probe")


def test_setting_roles_still_extend_an_overridden_capability(monkeypatch):
    monkeypatch.setattr(settings, "METADATA_EDITOR_ROLES", ["Governance Admin"], raising=False)
    caps.set_overrides({"metadata.runs": ((), [OPS])})

    assert not caps.has_capability([OPS], "metadata.runs")
    assert caps.has_capability([GOV], "metadata.runs")  # from the setting
    assert caps.roles_for("metadata.runs") == [GOV]
    assert caps.roles_for("metadata.runs", include_setting=False) == []


def test_override_delta_round_trips_to_the_wanted_roles():
    granted, revoked = caps.override_delta("sentinel.view", ["Super Admin", "application_admin", GOV])
    assert (granted, revoked) == ((APP,), (OPS,))
    assert caps.override_delta("sentinel.view", [GOV, OPS]) == ((), ())
    with pytest.raises(ValueError):
        caps.override_delta("sentinel.view", ["Made Up Role"])
    with pytest.raises(ValueError):
        caps.override_delta("approvals.security", [])


# --- persistence, history and refresh ------------------------------------------------


def test_save_persists_the_difference_and_records_who(db):
    assert _save(db, {"allowlist.manage": [GOV, OPS]}) == ["allowlist.manage"]

    row = db.get(RoleCapabilityOverrideModel, "allowlist.manage")
    assert (row.granted, row.revoked, row.updated_by) == ([OPS], [], "super@example.com")
    change = db.query(RoleCapabilityChangeModel).one()
    assert (change.action, change.roles_before, change.roles_after, change.changed_by) == (
        "set", [GOV], [GOV, OPS], "super@example.com",
    )
    assert caps.has_capability([OPS], "allowlist.manage")
    assert co.recent_changes(db)[0]["capability_label"] == "Manage the allowlist"


def test_saving_the_default_removes_the_row_and_no_op_saves_record_nothing(db):
    _save(db, {"allowlist.manage": [GOV, OPS]})
    assert _save(db, {"allowlist.manage": [GOV, OPS]}) == []
    _save(db, {"allowlist.manage": [GOV]})
    assert db.get(RoleCapabilityOverrideModel, "allowlist.manage") is None
    assert caps.override_for("allowlist.manage") is None
    assert db.query(RoleCapabilityChangeModel).count() == 2


def test_reset_one_and_reset_all(db):
    _save(db, {"allowlist.manage": [OPS], "feedback.manage": [APP]})

    assert co.reset(db, ["allowlist.manage"], actor_email="s", actor_roles=SUPER_ROLES) == ["allowlist.manage"]
    assert caps.granted_roles("allowlist.manage") == [GOV]
    assert caps.override_for("feedback.manage") is not None

    assert co.reset(db, None, actor_email="s", actor_roles=SUPER_ROLES) == ["feedback.manage"]
    assert caps.current_overrides() == {}
    assert db.query(RoleCapabilityOverrideModel).count() == 0
    assert [c.action for c in db.query(RoleCapabilityChangeModel).order_by(RoleCapabilityChangeModel.id)] == [
        "set", "set", "reset", "reset",
    ]


def test_another_replicas_save_is_picked_up_once_the_copy_is_stale(db, monkeypatch):
    co.load(db)
    db.add(RoleCapabilityOverrideModel(capability_id="ops.health", granted=[GOV], revoked=[]))
    db.commit()

    co.refresh_if_stale(db)  # still fresh: not re-read yet
    assert not caps.has_capability([GOV], "ops.health")

    monkeypatch.setattr(co, "REFRESH_SECONDS", 0.0)
    co.refresh_if_stale(db)
    assert caps.has_capability([GOV], "ops.health")


def test_a_failed_read_keeps_the_current_overrides():
    caps.set_overrides({"ops.health": ([GOV], ())})

    class Broken:
        def query(self, *_):
            raise RuntimeError("db down")

        def rollback(self):
            pass

    assert co.load(Broken()) == 0
    assert caps.has_capability([GOV], "ops.health")


def test_load_skips_rows_for_fixed_or_removed_capabilities(db):
    db.add_all([
        RoleCapabilityOverrideModel(capability_id="approvals.break_glass", granted=[APP], revoked=[]),
        RoleCapabilityOverrideModel(capability_id="retired.thing", granted=[APP], revoked=[]),
        RoleCapabilityOverrideModel(capability_id="training.upload", granted=[GOV], revoked=[]),
    ])
    db.commit()
    assert co.load(db) == 1
    assert caps.has_capability([GOV], "training.upload")
    assert not caps.has_capability([APP], "approvals.break_glass")


# --- lockout guards --------------------------------------------------------------------


def test_locked_rows_and_unknown_ids_are_refused(db):
    with pytest.raises(co.PermissionChangeError, match="can't be edited"):
        _save(db, {"approvals.break_glass": [APP]})
    with pytest.raises(co.PermissionChangeError, match="Unknown permission"):
        _save(db, {"made.up": []})


def test_user_role_can_never_manage_roles(db):
    with pytest.raises(co.PermissionChangeError, match="everyone signed in"):
        _save(db, {"roles.manage": ["User"]})


def test_managers_must_also_view(db):
    with pytest.raises(co.PermissionChangeError, match="must also be able to view"):
        _save(db, {"roles.manage": [GOV]})
    _save(db, {"roles.manage": [GOV], "roles.view": [APP, GOV]})
    assert caps.has_capability([GOV], "roles.manage")
    with pytest.raises(co.PermissionChangeError, match="must also be able to view"):
        _save(db, {"roles.view": [APP]})


def test_removing_the_last_mapped_manager_is_refused(db):
    _save(db, {"roles.manage": [APP], "roles.view": [APP]})
    db.query(RoleMappingModel).filter(RoleMappingModel.internal_role == "Super Admin").delete()
    db.commit()

    with pytest.raises(co.PermissionChangeError, match="Nobody would be left"):
        _save(db, {"roles.manage": []})
    with pytest.raises(co.PermissionChangeError, match="Nobody would be left"):
        co.reset(db, None, actor_email="s", actor_roles=SUPER_ROLES)
    # Nothing was written by the refused batch.
    assert caps.has_capability([APP], "roles.manage")


def test_non_super_admin_cannot_take_manage_away_from_themselves(db):
    _save(db, {"roles.manage": [APP, GOV], "roles.view": [APP, GOV]})
    with pytest.raises(co.PermissionChangeError, match="away from you"):
        _save(db, {"roles.manage": [GOV]}, roles=[APP], email="app@example.com")
    # Removing someone else's is fine.
    _save(db, {"roles.manage": [APP]}, roles=[APP], email="app@example.com")
    assert caps.granted_roles("roles.manage") == [APP]


def test_the_last_manager_mapping_cannot_be_deleted_or_repointed(db):
    owners = db.query(RoleMappingModel).filter(RoleMappingModel.external_role == "owners").one()
    with pytest.raises(co.PermissionChangeError, match="last mapping"):
        co.check_mapping_change(db, owners.id, None)
    with pytest.raises(co.PermissionChangeError, match="last mapping"):
        co.check_mapping_change(db, owners.id, "Ops Admin")
    co.check_mapping_change(db, owners.id, "super_admin")

    db.add(RoleMappingModel(external_role="break-glass", internal_role="Super Admin"))
    db.commit()
    co.check_mapping_change(db, owners.id, None)
