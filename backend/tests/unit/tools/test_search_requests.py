import pytest
from unittest.mock import MagicMock, patch
from app.tools.self_service.search_requests import search_requests
from tests.factories.request_factory import RequestFactory

# An admin who may see every request, so these tests exercise the filters, not the scoping.
ADMIN = {"_user_email": "admin@example.com", "_user_roles": "Super Admin"}

class TestSearchRequestsTool:
    
    @pytest.fixture
    def tool(self):
        return search_requests

    @pytest.mark.asyncio
    async def test_search_by_title(self, tool, db_session):
        with patch("app.tools.self_service.search_requests.get_db", side_effect=lambda: iter([db_session])):
            # Seed data
            RequestFactory.create(db_session, title="Finance Access Request", status="pending")
            RequestFactory.create(db_session, title="HR Data Access", status="completed")
            RequestFactory.create(db_session, title="Unrelated Thing", status="pending")
            
            # Execute
            result = await tool.execute(query="Finance", **ADMIN)
            
            # Verify
            assert result["count"] == 1
            assert result["requests"][0]["title"] == "Finance Access Request"

    @pytest.mark.asyncio
    async def test_search_by_id(self, tool, db_session):
        with patch("app.tools.self_service.search_requests.get_db", side_effect=lambda: iter([db_session])):
            # Seed data
            RequestFactory.create(db_session, id="req-123-abc", title="Target")
            RequestFactory.create(db_session, id="req-456-def", title="Other")
            
            # Execute
            result = await tool.execute(query="123", **ADMIN)
            
            # Verify
            assert result["count"] == 1
            assert result["requests"][0]["id"] == "req-123-abc"

    @pytest.mark.asyncio
    async def test_filter_by_status(self, tool, db_session):
         with patch("app.tools.self_service.search_requests.get_db", side_effect=lambda: iter([db_session])):
            # Seed data
            RequestFactory.create(db_session, title="A", status="pending")
            RequestFactory.create(db_session, title="B", status="completed")
            RequestFactory.create(db_session, title="C", status="pending")
            
            # Execute
            result = await tool.execute(status="pending", **ADMIN)
            
            # Verify
            assert result["count"] == 2
            for req in result["requests"]:
                assert req["status"] == "pending"

    @pytest.mark.asyncio
    async def test_limit(self, tool, db_session):
         with patch("app.tools.self_service.search_requests.get_db", side_effect=lambda: iter([db_session])):
            # Seed data
            for i in range(10):
                RequestFactory.create(db_session, title=f"Bulk {i}")
                
            # Execute
            result = await tool.execute(limit=3, **ADMIN)
            
            # Verify
            assert result["count"] == 3
            # Should be newest first
            assert result["requests"][0]["title"] == "Bulk 9"

    @pytest.mark.asyncio
    async def test_no_results(self, tool, db_session):
         with patch("app.tools.self_service.search_requests.get_db", side_effect=lambda: iter([db_session])):
            result = await tool.execute(query="Nonexistent", **ADMIN)
            assert result["count"] == 0
            assert result["requests"] == []


class TestSearchRequestsScoping:
    """The requester side never answers more broadly than the caller may see."""

    @pytest.mark.asyncio
    async def test_a_call_without_an_identity_is_refused(self, db_session):
        with patch("app.tools.self_service.search_requests.get_db", side_effect=lambda: iter([db_session])):
            RequestFactory.create(db_session, title="Somebody else's request")
            result = await search_requests.execute()
            assert result["status"] == "error" and "requests" not in result

    @pytest.mark.asyncio
    async def test_a_user_sees_only_their_own_requests(self, db_session):
        with patch("app.tools.self_service.search_requests.get_db", side_effect=lambda: iter([db_session])):
            RequestFactory.create(db_session, title="Mine", requester_email="me@example.com")
            RequestFactory.create(db_session, title="Theirs", requester_email="someone@example.com")
            # No roles at all is still scoped, never widened.
            for roles in ("User", None):
                result = await search_requests.execute(_user_email="me@example.com", _user_roles=roles)
                assert [r["title"] for r in result["requests"]] == ["Mine"]
