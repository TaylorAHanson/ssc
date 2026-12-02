"""Discover domain tags and inherited tags, as the Metadata Manager shows them.

Databricks Discover domains are built on key-only governed tags: the domain
``Supply Chain`` is the tag key ``Supply Chain`` with no value, and its subdomain
``Procurement`` is the key ``Supply Chain/Procurement`` (``/`` is reserved for
subdomains, so it's never in a top-level key). Tagging a catalog or schema puts
everything in it in the domain, but ``information_schema`` reports such a tag only
on the catalog or schema it was set on, so a table that is in a domain through its
schema shows no tag of its own.

Neither function here calls Databricks: domains come from the cache the data-asset
sync fills (``discover_domains.refresh_domain_cache``) and inherited tags from the
observed snapshot.
"""
from __future__ import annotations

import logging
from typing import List

from sqlalchemy.orm import Session

from app.services.metadata import observed
from app.services.metadata.types import DomainTag, InheritedTag, ObjectKey

logger = logging.getLogger(__name__)


def domain_tags(db: Session) -> List[DomainTag]:
    """Every published domain and subdomain in the cache, sorted by tag key; empty until a sync has read them."""
    from app.services.discover_domains import load_domain_index

    try:
        index = load_domain_index(db)
    except Exception as e:  # noqa: BLE001 - labelling is cosmetic; never fail the page for it
        logger.warning("Could not read the cached Discover domains, so domain tags aren't labelled: %s", e)
        return []
    out: List[DomainTag] = []
    for d in index.by_id.values():
        parent = index.parent(d) if d.is_subdomain else None
        out.append(DomainTag(
            key=d.tag_key,
            kind="subdomain" if d.is_subdomain else "domain",
            name=d.name,
            parent_key=parent.tag_key if parent is not None else None,
        ))
    out.extend(_subdomain_shaped(db, out))
    out.sort(key=lambda t: t.key.lower())
    return out


def _subdomain_shaped(db: Session, known: List[DomainTag]) -> List[DomainTag]:
    """Governed keys ``{domain}/{name}`` under a cached domain that the domain list doesn't have.

    Unity Catalog refuses ``/`` in ordinary tag keys; only Discover makes such keys,
    for subdomains. The domain list can lag behind (a subdomain still in draft, or the
    sync identity can't see it) while the tag is already on tables, and it should
    still read as a subdomain rather than as a key nobody recognizes.
    """
    parents = {t.key.lower(): t for t in known if t.kind == "domain"}
    have = {t.key.lower() for t in known}
    out: List[DomainTag] = []
    for key in observed.governed_tags(db):
        head, sep, name = key.partition("/")
        parent = parents.get(head.lower()) if sep else None
        if parent is None or not name or "/" in name or key.lower() in have:
            continue
        have.add(key.lower())
        out.append(DomainTag(key=key, kind="subdomain", name=name, parent_key=parent.key))
    return out


def inherited_tags(db: Session, key: ObjectKey, own_keys: List[str]) -> List[InheritedTag]:
    """Tags ``key`` gets from its schema and catalog, nearest level first; none for catalogs and columns.

    ``own_keys`` are the keys the object carries itself (desired or observed); those
    aren't inherited. Only parents Unity Catalog still reports count.
    """
    if key.level not in ("schema", "relation"):
        return []
    parents = [ObjectKey(catalog=key.catalog)]
    if key.level == "relation":
        parents.insert(0, ObjectKey(catalog=key.catalog, schema_name=key.schema_name))
    seen = observed.get_observed(db, [p.fqn_key for p in parents])
    taken = set(own_keys)
    out: List[InheritedTag] = []
    for parent in parents:
        state = seen.get(parent.fqn_key)
        if state is None or not state.present:
            continue
        for tag_key in sorted(state.tags, key=str.lower):
            if tag_key in taken:
                continue
            taken.add(tag_key)
            out.append(InheritedTag(
                key=tag_key, value=state.tags[tag_key], source=state.key.name,
                source_type="schema" if parent.level == "schema" else "catalog",
            ))
    return out
