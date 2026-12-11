"""DELETE /requests/{id} withdraws a waiting metadata change and refuses one that was already saved."""

import pytest
from fastapi import HTTPException

from app.api.v1.requests import delete_request
from app.db import RequestModel
from app.db.metadata import MetadataChangeSetModel, MetadataEventModel
from app.models.user import User

OWNER = User(id="owner@example.com", email="owner@example.com", full_name="Owner", roles=[], is_active=True)


def _request(db, request_id, type_="metadata_change"):
    db.add(RequestModel(id=request_id, type=type_, title="t", status="pending", requester_email=OWNER.email))
    db.commit()


def _change_set(db, cs_id, request_id, *, events=0):
    db.add(MetadataChangeSetModel(id=cs_id, actor=OWNER.email, source="ui", request_id=request_id, summary={},
                                  result={"status": "pending_approval", "request_id": request_id,
                                          "preview": {}, "message": "Sent 1 change for approval."}))
    for n in range(events):
        db.add(MetadataEventModel(change_set_id=cs_id, object_id=f"o{n}", fqn_key=f"c.s.t{n}", action="tag_set",
                                  key="pii", source="ui"))
    db.commit()


def test_deleting_a_waiting_metadata_request_withdraws_its_change(db_session):
    _request(db_session, "req-w")
    _change_set(db_session, "cs-w", "req-w")

    delete_request("req-w", current_user=OWNER, db=db_session)

    assert db_session.get(RequestModel, "req-w") is None
    claim = db_session.get(MetadataChangeSetModel, "cs-w")
    db_session.refresh(claim)
    assert claim.result["status"] == "rejected" and claim.result["request_id"] is None
    assert "Withdrawn" in claim.result["message"]


def test_deleting_an_already_saved_metadata_request_is_refused(db_session):
    _request(db_session, "req-r")
    _change_set(db_session, "cs-r", "req-r", events=1)

    with pytest.raises(HTTPException) as exc_info:
        delete_request("req-r", current_user=OWNER, db=db_session)

    assert exc_info.value.status_code == 409
    assert "Undo" in exc_info.value.detail
    assert db_session.get(RequestModel, "req-r") is not None


def test_other_request_types_still_delete(db_session):
    _request(db_session, "req-o", type_="workspace")

    delete_request("req-o", current_user=OWNER, db=db_session)

    assert db_session.get(RequestModel, "req-o") is None
