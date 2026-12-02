"""``search_context_catalog`` also lists the catalog's domains, so there's no separate domain tool."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from unittest.mock import patch

from app.db.base import Base
from app.services.context_catalog_service import ContextCatalogService
from app.tools.context_catalog.search_context_catalog import search_context_catalog


class _Session:
    """The test session, kept open when the tool closes its own."""

    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def close(self):
        pass


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    finance = ContextCatalogService.create_domain(session, name="Finance")
    ContextCatalogService.create_domain(session, name="Architecture")
    ContextCatalogService.create_document(
        session, domain_id=finance.id, title="Tooling allowance",
        body_markdown="The finance team approves every purchase over five hundred dollars.")
    with patch("app.tools.context_catalog.search_context_catalog.get_db",
               side_effect=lambda: iter([_Session(session)])):
        yield session
    session.close()
    engine.dispose()


def _names(out):
    return sorted(d["name"] for d in out["domains"])


@pytest.mark.asyncio
async def test_no_query_lists_the_domains(db):
    out = await search_context_catalog.execute()
    assert _names(out) == ["Architecture", "Finance"]
    finance = next(d for d in out["domains"] if d["name"] == "Finance")
    assert finance["document_count"] == 1 and finance["slug"]


@pytest.mark.asyncio
async def test_a_domain_can_be_named_instead_of_its_slug(db):
    out = await search_context_catalog.execute(query="purchase", domain_slug="FINANCE")
    assert [p["document_title"] for p in out["passages"]] == ["Tooling allowance"]
    assert "domains" not in out


@pytest.mark.asyncio
async def test_an_unknown_domain_or_a_miss_returns_the_domains(db):
    unknown = await search_context_catalog.execute(query="purchase", domain_slug="marketing")
    assert unknown["count"] == 0 and "no domain 'marketing'" in unknown["note"]
    assert _names(unknown) == ["Architecture", "Finance"]

    miss = await search_context_catalog.execute(query="kubernetes")
    assert miss["count"] == 0 and _names(miss) == ["Architecture", "Finance"]
