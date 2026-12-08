"""Only an approval's designated approvers act on it; Super Admin break-glass is opt-in.

Admins see approvals of the types their role owns, but seeing one doesn't make them
its approver. A Super Admin acts on an approval addressed to someone else only while
``APPROVALS_SUPER_ADMIN_BREAK_GLASS`` is on, and each such decision is recorded on the
approval, on its fact and as a separate ``break_glass_override`` fact.
"""
import pytest
from fastapi import HTTPException

from app.api.v1.approvals import get_approval, get_approvals
from app.api.v1.requests import (
    SELF_APPROVAL_DETAIL,
    _authorize_approval_actor,
    approve_request,
    reject_request,
)
from app.core.config import settings
from app.db import ApprovalModel, EventModel, RequestModel
from app.models.user import User
from app.services import approval_scope
from app.tools.self_service.search_requests import search_requests

GROUP = "UC Approvers"
OWNER_EMAIL = "owner@example.com"


def _user(email, roles=(), groups=()):
    return User(id=email, email=email, full_name=email, roles=list(roles),
                entitlements=[email, *groups], is_active=True)


SUPER = _user("super@example.com", roles=["Super Admin"])
APP_ADMIN = _user("app@example.com", roles=["Application Admin"])
SUPER_AND_APP = _user("both@example.com", roles=["Super Admin", "Application Admin"])
GOV_ADMIN = _user("gov@example.com", roles=["Governance Admin"])
MEMBER = _user("member@example.com", groups=["UC Approvers"])
OWNER = _user(OWNER_EMAIL)


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.setattr(settings, "APPROVALS_DENY_SELF_APPROVAL", True)
    monkeypatch.setattr(settings, "APPROVALS_SUPER_ADMIN_BREAK_GLASS", False)


@pytest.fixture
def break_glass(monkeypatch):
    monkeypatch.setattr(settings, "APPROVALS_SUPER_ADMIN_BREAK_GLASS", True)


def _add(db, request_id, *, approval_type="platform_admin", role=None, email=None,
         requester="requester@example.com", request_type="rbac_access_change"):
    db.add(RequestModel(id=request_id, type=request_type, title=f"Request {request_id}",
                        status="pending", requester_email=requester))
    db.add(ApprovalModel(id=f"appr-{request_id}", request_id=request_id, approval_type=approval_type,
                         status="pending", requested_by=requester, requested_by_email=requester,
                         assigned_to_role=role, assigned_to_email=email))
    db.commit()


def _approval(db, request_id):
    db.expire_all()
    return db.get(ApprovalModel, f"appr-{request_id}")


def _facts(db, request_id, fact_type):
    return [f.event_data for f in db.query(EventModel).filter(
        EventModel.request_id == request_id, EventModel.event_type == fact_type).all()]


def _forbidden(fn, *args, **kwargs):
    with pytest.raises(HTTPException) as exc_info:
        fn(*args, **kwargs)
    assert exc_info.value.status_code == 403
    return exc_info.value.detail


# --- Data access: only the designated approvers ------------------------------------


@pytest.mark.parametrize("admin", [SUPER, APP_ADMIN, SUPER_AND_APP, GOV_ADMIN], ids=lambda u: "+".join(u.roles))
def test_admins_cant_approve_a_data_access_gate_they_arent_designated_for(db_session, admin):
    # An access rule change: an Application Admin step routed to the type's approver group.
    _add(db_session, "req-access", role=GROUP)

    _forbidden(approve_request, "req-access", current_user=admin, db=db_session)
    _forbidden(reject_request, "req-access", {"rejection_note": "no"}, current_user=admin, db=db_session)
    assert _approval(db_session, "req-access").status == "pending"
    assert _facts(db_session, "req-access", "approval_received") == []


def test_the_designated_group_member_approves_a_data_access_gate(db_session):
    _add(db_session, "req-access", role=GROUP)

    approve_request("req-access", current_user=MEMBER, db=db_session)

    approval = _approval(db_session, "req-access")
    assert (approval.status, approval.approved_by, approval.break_glass) == ("approved", MEMBER.email, False)
    [fact] = _facts(db_session, "req-access", "approval_received")
    assert "break_glass" not in fact
    assert _facts(db_session, "req-access", "break_glass_override") == []


def test_a_data_owner_gate_goes_only_to_the_owner(db_session):
    _add(db_session, "req-owner", approval_type="data_owner", email=OWNER_EMAIL, request_type="data_access")

    _forbidden(approve_request, "req-owner", current_user=SUPER, db=db_session)
    _forbidden(approve_request, "req-owner", current_user=APP_ADMIN, db=db_session)
    approve_request("req-owner", current_user=OWNER, db=db_session)
    assert _approval(db_session, "req-owner").status == "approved"


def test_the_refusal_names_who_the_approval_is_addressed_to(db_session):
    _add(db_session, "req-access", role=GROUP)
    _add(db_session, "req-manager", approval_type="manager", request_type="workspace_access")

    detail = _forbidden(_authorize_approval_actor, _approval(db_session, "req-access"), SUPER)
    assert f"({GROUP})" in detail
    # A manager step with no manager resolved has nobody designated: say so, and how to fix it.
    detail = _forbidden(_authorize_approval_actor, _approval(db_session, "req-manager"), SUPER)
    assert "names no approver" in detail
    assert "break-glass" in detail
    assert approval_scope.designated_label(_approval(db_session, "req-manager")) == "nobody"
    assert approval_scope.designated_label(_approval(db_session, "req-access")) == GROUP


# --- Gates whose designated approver is an admin role -------------------------------


def test_application_admins_act_on_an_application_admin_step_that_names_nobody(db_session):
    _add(db_session, "req-app", request_type="catalog_schema_table")
    _add(db_session, "req-app-2", request_type="catalog_schema_table")

    _forbidden(approve_request, "req-app", current_user=SUPER, db=db_session)
    approve_request("req-app", current_user=APP_ADMIN, db=db_session)
    assert _approval(db_session, "req-app").status == "approved"

    # A Super Admin also mapped to Application Admin is a designated approver, not break-glass.
    approve_request("req-app-2", current_user=SUPER_AND_APP, db=db_session)
    assert _approval(db_session, "req-app-2").break_glass is False
    assert _facts(db_session, "req-app-2", "break_glass_override") == []


def test_a_step_addressed_to_the_governance_admin_role_goes_to_governance_admins(db_session):
    _add(db_session, "req-gov", approval_type="platform_admin", role="Governance Admin",
         request_type="metadata_change")

    _forbidden(approve_request, "req-gov", current_user=SUPER, db=db_session)
    _forbidden(approve_request, "req-gov", current_user=APP_ADMIN, db=db_session)
    approve_request("req-gov", current_user=GOV_ADMIN, db=db_session)
    assert _approval(db_session, "req-gov").status == "approved"


# --- Break-glass ---------------------------------------------------------------------


def test_break_glass_off_by_default():
    assert settings.model_fields["APPROVALS_SUPER_ADMIN_BREAK_GLASS"].default is False
    from app.core.settings_store import EDITABLE_FIELDS
    field = next(f for f in EDITABLE_FIELDS if f["key"] == "APPROVALS_SUPER_ADMIN_BREAK_GLASS")
    assert (field["group"], field["type"]) == ("Approvals", "bool")


def test_break_glass_on_lets_a_super_admin_approve_and_records_it(db_session, break_glass):
    _add(db_session, "req-access", role=GROUP)

    approve_request("req-access", current_user=SUPER, db=db_session)

    approval = _approval(db_session, "req-access")
    assert (approval.status, approval.approved_by, approval.break_glass) == ("approved", SUPER.email, True)
    [fact] = _facts(db_session, "req-access", "approval_received")
    assert fact["break_glass"] is True
    assert fact["designated_approver"] == GROUP
    [audit] = _facts(db_session, "req-access", "break_glass_override")
    assert audit["decision"] == "approved"
    assert audit["decided_by"] == SUPER.email
    assert audit["designated_approver"] == GROUP
    assert audit["approval_type"] == "platform_admin"
    assert audit["actor"] == SUPER.email


def test_break_glass_rejection_is_recorded_too(db_session, break_glass):
    _add(db_session, "req-owner", approval_type="data_owner", email=OWNER_EMAIL, request_type="data_access")

    reject_request("req-owner", {"rejection_note": "owner has left"}, current_user=SUPER, db=db_session)

    assert _approval(db_session, "req-owner").break_glass is True
    [fact] = _facts(db_session, "req-owner", "request_rejected")
    assert (fact["break_glass"], fact["designated_approver"]) == (True, OWNER_EMAIL)
    [audit] = _facts(db_session, "req-owner", "break_glass_override")
    assert audit["decision"] == "rejected"


def test_break_glass_covers_a_step_with_nobody_designated(db_session, break_glass):
    _add(db_session, "req-manager", approval_type="manager", request_type="workspace_access")

    approve_request("req-manager", current_user=SUPER, db=db_session)
    [audit] = _facts(db_session, "req-manager", "break_glass_override")
    assert audit["designated_approver"] == "nobody"


def test_break_glass_is_only_for_super_admins(db_session, break_glass):
    _add(db_session, "req-access", role=GROUP)
    _forbidden(approve_request, "req-access", current_user=APP_ADMIN, db=db_session)
    _forbidden(approve_request, "req-access", current_user=GOV_ADMIN, db=db_session)


def test_break_glass_doesnt_lift_the_self_approval_block(db_session, break_glass):
    _add(db_session, "req-own", role=GROUP, requester=SUPER.email)

    detail = _forbidden(approve_request, "req-own", current_user=SUPER, db=db_session)
    assert detail == SELF_APPROVAL_DETAIL
    assert _facts(db_session, "req-own", "break_glass_override") == []


def test_a_designated_super_admin_isnt_recorded_as_break_glass(db_session, break_glass):
    _add(db_session, "req-mine", approval_type="data_owner", email=SUPER.email, request_type="data_access")

    approve_request("req-mine", current_user=SUPER, db=db_session)
    assert _approval(db_session, "req-mine").break_glass is False
    assert _facts(db_session, "req-mine", "break_glass_override") == []


def test_designated_approval_is_preferred_over_break_glass(db_session, break_glass):
    """With two steps pending, the one the caller is designated for is the one acted on."""
    _add(db_session, "req-two", role=GROUP)
    db_session.add(ApprovalModel(id="appr-req-two-b", request_id="req-two", approval_type="data_owner",
                                 status="pending", requested_by="r", requested_by_email="r",
                                 assigned_to_email=SUPER.email))
    db_session.commit()

    approve_request("req-two", current_user=SUPER, db=db_session)
    db_session.expire_all()
    assert db_session.get(ApprovalModel, "appr-req-two-b").status == "approved"
    assert db_session.get(ApprovalModel, "appr-req-two").status == "pending"
    assert _facts(db_session, "req-two", "break_glass_override") == []


# --- Visibility stays; acting is flagged per row --------------------------------------


def test_admins_still_see_approvals_they_cant_act_on(db_session):
    _add(db_session, "req-access", role=GROUP)

    [seen] = get_approvals(status="pending", current_user=SUPER, db=db_session)
    assert (seen.requestId, seen.canAct, seen.actsByBreakGlass) == ("req-access", False, False)
    [seen] = get_approvals(status="pending", current_user=APP_ADMIN, db=db_session)
    assert seen.canAct is False
    assert get_approval("appr-req-access", current_user=SUPER, db=db_session).canAct is False
    [seen] = get_approvals(status="pending", current_user=MEMBER, db=db_session)
    assert (seen.canAct, seen.actsByBreakGlass) == (True, False)


def test_inbox_marks_break_glass_rows(db_session, break_glass):
    _add(db_session, "req-access", role=GROUP)

    [seen] = get_approvals(status="pending", current_user=SUPER, db=db_session)
    assert (seen.canAct, seen.actsByBreakGlass) == (True, True)

    approve_request("req-access", current_user=SUPER, db=db_session)
    [handled] = get_approvals(status="approved", current_user=SUPER, db=db_session)
    assert handled.breakGlass is True


@pytest.mark.asyncio
async def test_the_assistant_is_told_which_approvals_the_user_can_act_on(db_session, monkeypatch):
    _add(db_session, "req-access", role=GROUP)
    _add(db_session, "req-app", request_type="catalog_schema_table")
    monkeypatch.setattr("app.tools.self_service.search_requests.get_db", lambda: iter([db_session]))

    out = await search_requests.execute(side="approver", _user_email=APP_ADMIN.email,
                                        _user_roles="Application Admin", _user_entitlements=APP_ADMIN.email)
    assert {a["request_id"]: a["you_can_act"] for a in out["approvals"]} == {
        "req-access": False, "req-app": True,
    }
