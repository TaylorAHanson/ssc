"""group_lookup / member_lookup are offered only when a corporate directory is connected."""
import pytest

from app.core.config import settings
from app.tools.self_service.identity_groups import _normalize_member, group_lookup, member_lookup


@pytest.mark.parametrize("provider, offered", [
    ("noop", False), ("", False), ("something-else", False), ("lmws", True), ("REST", True)])
def test_lookups_hide_without_a_directory(monkeypatch, provider, offered):
    monkeypatch.setattr(settings, "IDENTITY_PROVIDER", provider)
    assert member_lookup.is_available() is offered
    assert group_lookup.is_available() is offered


def test_member_lookup_points_the_callers_own_groups_at_get_user_context():
    assert "get_user_context" in member_lookup.description


def test_an_email_is_reduced_to_the_username():
    assert _normalize_member(" jdoe@example.com ") == "jdoe"
    assert _normalize_member("jdoe") == "jdoe"
