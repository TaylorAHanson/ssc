"""``search_databricks_docs`` finds pages and reads the best ones in one call, or reads one given url."""
from unittest.mock import AsyncMock, patch

import pytest

from app.tools.web import search_databricks_docs as sdd

DOCS = "https://docs.databricks.com"
CFG = {"allowed_domains": ["docs.databricks.com"], "max_results": 10}
SITEMAP = [f"{DOCS}/en/delta/clustering.html", f"{DOCS}/en/delta/merge.html", f"{DOCS}/en/sql/index.html"]


def _fetched(url, **_kw):
    return {"ok": True, "url": url, "title": f"Title of {url.rsplit('/', 1)[-1]}", "text": f"text of {url}"}


@pytest.fixture
def web():
    fetch = AsyncMock(side_effect=_fetched)
    with patch.object(sdd, "web_config", return_value=CFG), \
            patch.object(sdd, "get_sitemap_urls", AsyncMock(return_value=SITEMAP)), \
            patch.object(sdd, "safe_fetch", fetch):
        yield fetch


@pytest.mark.asyncio
async def test_a_search_reads_the_best_page(web):
    out = await sdd.search_databricks_docs.execute(query="delta liquid clustering")
    first, *rest = out["results"]
    assert first["url"].endswith("clustering.html") and first["content"].startswith("text of")
    assert all("content" not in r for r in rest)
    assert web.await_count == 1


@pytest.mark.asyncio
async def test_read_zero_returns_links_only(web):
    out = await sdd.search_databricks_docs.execute(query="delta", read=0)
    assert out["count"] == 2 and all("content" not in r for r in out["results"])
    web.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_url_reads_that_page(web):
    out = await sdd.search_databricks_docs.execute(url=f"{DOCS}/en/sql/index.html")
    assert out["ok"] and out["content"] == f"text of {DOCS}/en/sql/index.html"
    assert "instructions" in out["note"]


@pytest.mark.asyncio
async def test_an_unapproved_url_is_refused_without_fetching(web):
    out = await sdd.search_databricks_docs.execute(url="https://evil.example.com/page")
    assert out["ok"] is False and "not allowed" in out["error"]
    web.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_page_that_fails_to_load_keeps_its_link(web):
    web.side_effect = lambda url, **_kw: {"ok": False, "url": url, "error": "timeout"}
    out = await sdd.search_databricks_docs.execute(query="delta merge")
    assert out["results"][0]["read_error"] == "timeout" and out["results"][0]["url"].endswith("merge.html")


@pytest.mark.asyncio
async def test_neither_query_nor_url(web):
    assert (await sdd.search_databricks_docs.execute())["ok"] is False
