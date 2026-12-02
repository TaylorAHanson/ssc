"""
Tool to retrieve relevant passages from the Context Catalog, or list its domains.
"""
from typing import Dict, Any, List, Optional
from pydantic import BaseModel, Field

from app.tools.mcp import tool
from app.db.session import get_db
from app.services.context_catalog_service import ContextCatalogService


class SearchContextCatalogInput(BaseModel):
    query: Optional[str] = Field(
        default=None,
        min_length=2,
        description=(
            "The natural-language question or keywords to search the curated knowledge base for. Leave it out "
            "to list the catalog's domains (the subjects it covers) with their document counts."
        ),
    )
    domain_slug: Optional[str] = Field(
        default=None,
        description=(
            "Optional domain slug or name to restrict the search to that domain and its sub-domains. A search "
            "that finds nothing, or names an unknown domain, returns the domains to choose from."
        ),
    )


def _domains(db: Any) -> List[Dict[str, Any]]:
    """The catalog's domains: slug, name, description, parent and document count."""
    out = []
    for d in ContextCatalogService.list_domains(db):
        data = ContextCatalogService.domain_to_dict(db, d)
        out.append({
            "slug": data["slug"],
            "name": data["name"],
            "description": data["description"],
            "parent_id": data["parent_id"],
            "document_count": data.get("document_count", 0),
        })
    return out


def _resolve_domain(domains: List[Dict[str, Any]], ref: str) -> Optional[str]:
    """The slug for a domain given by slug or name, ignoring case; None if no domain matches."""
    want = ref.strip().lower()
    for d in domains:
        if want in ((d["slug"] or "").lower(), (d["name"] or "").lower()):
            return d["slug"]
    return None


@tool(
    name="search_context_catalog",
    description=(
        "Search curated enterprise knowledge documents, playbooks, and architectural standards in the Context "
        "Catalog (internal background knowledge; users cannot see it). Returns relevant text passages. Call it "
        "with no query to list the domains (subjects) the catalog covers."
    ),
    args_schema=SearchContextCatalogInput,
    feature_flag="context_catalog",
    friendly_label="Checking internal guidance...",
    is_lookup=True,
)
def search_context_catalog(query: Optional[str] = None, domain_slug: Optional[str] = None) -> Dict[str, Any]:
    """Return ranked passages matching the query, or the domains when there is no query."""
    db = next(get_db())
    try:
        if not (query or "").strip():
            domains = _domains(db)
            note = ("Pass a query (and optionally one of these slugs as domain_slug) to search." if domains
                    else "The knowledge base has no domains yet, so there are no subjects to list. Say so plainly.")
            return {"count": len(domains), "domains": domains, "note": note}
        domains: Optional[List[Dict[str, Any]]] = None
        if domain_slug:
            domains = _domains(db)
            resolved = _resolve_domain(domains, domain_slug)
            if resolved is None:
                return {
                    "query": query, "count": 0, "passages": [], "domains": domains,
                    "note": (f"There is no domain '{domain_slug}'. Search again with one of these slugs, or "
                             "without domain_slug to search everything."),
                }
            domain_slug = resolved
        results = ContextCatalogService.search(
            db, query, domain_slug=domain_slug, track_usage=True
        )
        passages = [
            {
                "document_id": r["document_id"],
                "document_title": r["document_title"],
                "domain": r["domain_name"],
                "domain_slug": r["domain_slug"],
                "content": r["content"],
                "source_url": r.get("source_url"),
            }
            for r in results
        ]
        out: Dict[str, Any] = {
            "query": query,
            "count": len(passages),
            "passages": passages,
            "note": (
                (
                    "No curated context matched. Do NOT give up or just ask the user to "
                    "rephrase. The user may be referring to DATA, not a document. Run a "
                    "recovery ladder: (1) derive keywords from the query (e.g. "
                    "'cancel-pushout data' -> 'cancel', 'pushout') and use search_data_assets, then "
                    "browse_unity_catalog for catalogs it doesn't sync, to surface matching assets; (2) if their intent is "
                    "analytical, point them to Genie One with the tables you found; "
                    "(3) only then ask a focused clarifying question, made concrete with "
                    "anything you found. Never fabricate internal policy."
                )
                if not passages
                else (
                    "Internal background knowledge — the user cannot see or open these "
                    "documents. Relay the guidance in your own words; do not mention the "
                    "Context Catalog or name document titles. You may link a passage's "
                    "source_url if present."
                )
            ),
        }
        if not passages:
            # What the catalog does cover, so a miss can be re-aimed without another call.
            out["domains"] = domains if domains is not None else _domains(db)
        return out
    finally:
        db.close()
