"""Who can access a Discover asset: the principals that hold a grant on it, and which are the viewer's.

Two sources, best first:

1. **Unity Catalog's effective grants**, read as the viewer. These are complete,
   include grants inherited from the catalog and schema, and are the truth. Unity
   Catalog only shows them to the asset's owner, someone with MANAGE on it, or a
   metastore admin, so most viewers get a permission error here.
2. **The access rules** (the RBAC ledger the platform governs grants from). Anyone
   may read these, but grants made outside them (ownership, manual grants) are
   missing, so the result is marked incomplete and says so.

Each grant is flagged ``yours`` when its principal is the viewer or one of their
groups. The frontend combines that with the "accessible to me" scan to decide
whether to offer "Request access", so the button and this list can't disagree.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# Privileges that let a principal read rows, after normalising to upper case with spaces.
READ_PRIVILEGES = {"SELECT", "ALL PRIVILEGES"}
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_MAX_PAGES = 5
_MAX_SP_LOOKUPS = 10


def _norm_privilege(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "").strip().upper().replace("_", " ")


def _principal_type(name: str) -> str:
    if "@" in name:
        return "user"
    if _UUID_RE.match(name):
        return "service_principal"
    return "group"


def _inherited_label(kind: Any, name: Any) -> Optional[str]:
    if not name:
        return None
    kind_text = str(getattr(kind, "value", kind) or "").strip().lower()
    return f"{kind_text} {name}" if kind_text else str(name)


def grants_from_unity_catalog(client: Any, full_name: str) -> List[Dict[str, Any]]:
    """Effective grants on a table, view or metric view, read as the caller. Raises if Unity Catalog refuses."""
    grants: Dict[str, Dict[str, Any]] = {}
    page_token = None
    for _ in range(_MAX_PAGES):
        resp = client.grants.get_effective("table", full_name, page_token=page_token)
        for assignment in getattr(resp, "privilege_assignments", None) or []:
            principal = str(getattr(assignment, "principal", "") or "").strip()
            if not principal:
                continue
            entry = grants.setdefault(principal, {"principal": principal, "privileges": []})
            for p in getattr(assignment, "privileges", None) or []:
                privilege = _norm_privilege(getattr(p, "privilege", None))
                if privilege:
                    entry["privileges"].append({
                        "privilege": privilege,
                        "inherited_from": _inherited_label(getattr(p, "inherited_from_type", None),
                                                           getattr(p, "inherited_from_name", None)),
                    })
        page_token = getattr(resp, "next_page_token", None)
        if not page_token:
            break
    return list(grants.values())


def grants_from_access_rules(db: Any, full_name: str) -> List[Dict[str, Any]]:
    """Grants the access rules make on this asset, its schema and its catalog."""
    from app.services.rbac import ledger

    catalog, schema, obj = (full_name.split(".") + ["", "", ""])[:3]
    result = ledger.find_access(db, catalog=catalog, schema_name=schema, object_name=obj, limit=200)
    grants: Dict[str, Dict[str, Any]] = {}
    for m in result.matches:
        entry = grants.setdefault(m.principal_name, {"principal": m.principal_name, "privileges": []})
        inherited = None
        if m.via == "parent":
            level = (m.securable_type or "").strip().lower()
            name = m.catalog if level == "catalog" else f"{m.catalog}.{m.schema_name}"
            inherited = f"{level} {name}".strip()
        for privilege in m.privileges:
            p = _norm_privilege(privilege)
            if p and not any(x["privilege"] == p and x["inherited_from"] == inherited for x in entry["privileges"]):
                entry["privileges"].append({"privilege": p, "inherited_from": inherited})
    return list(grants.values())


def _service_principal_names(client: Any, ids: Iterable[str]) -> Dict[str, str]:
    """Display names for service principal application ids; whatever can't be read is left out."""
    out: Dict[str, str] = {}
    for app_id in list(ids)[:_MAX_SP_LOOKUPS]:
        try:
            for sp in client.service_principals.list(filter=f'applicationId eq "{app_id}"',
                                                     attributes="displayName,applicationId"):
                name = getattr(sp, "display_name", None)
                if isinstance(name, str) and name.strip():
                    out[app_id] = name
                break
        except Exception as e:  # noqa: BLE001 - names are a nicety; keep the id
            logger.debug("Could not name service principal %s: %s", app_id, e)
            break
    return out


def describe_access(grants: List[Dict[str, Any]], my_principals: Iterable[str],
                    sp_names: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """Add ``principal_type``, ``display_name``, ``yours`` and ``can_read`` to each grant; theirs and readers first."""
    mine = {p.strip().lower() for p in my_principals if p and p.strip()}
    names = sp_names or {}
    out = []
    for g in grants:
        principal = g["principal"]
        kind = _principal_type(principal)
        out.append({
            **g,
            "principal_type": kind,
            "display_name": names.get(principal) or principal,
            "yours": principal.strip().lower() in mine,
            "can_read": any(p["privilege"] in READ_PRIVILEGES for p in g["privileges"]),
        })
    out.sort(key=lambda g: (not g["yours"], not g["can_read"], g["principal_type"] != "group",
                            g["display_name"].lower()))
    return out


def load_asset_access(db: Any, full_name: str, client: Any, my_principals: List[str]) -> Dict[str, Any]:
    """The ``/databricks/access`` payload for one asset; see the module docstring."""
    response: Dict[str, Any] = {"table_name": full_name, "source": None, "complete": False,
                                "note": None, "owner": None, "grants": []}
    if client is not None:
        try:
            owner = getattr(client.tables.get(full_name), "owner", None)
            response["owner"] = owner if isinstance(owner, str) and owner else None
        except Exception as e:  # noqa: BLE001 - the owner is a nicety
            logger.debug("Could not read the owner of %s: %s", full_name, e)

    grants: Optional[List[Dict[str, Any]]] = None
    if client is not None:
        try:
            grants = grants_from_unity_catalog(client, full_name)
            response.update(source="unity_catalog", complete=True)
        except Exception as e:  # noqa: BLE001 - most viewers can't list grants; fall back to the rules
            logger.info("Effective grants on %s unavailable to the viewer: %s", full_name, e)
    if grants is None:
        try:
            grants = grants_from_access_rules(db, full_name)
            response.update(
                source="access_rules",
                note=("Only the asset's owner, someone who manages it, or a metastore admin can list every "
                      "grant in Unity Catalog, so this shows the grants made through the access rules. "
                      "Ownership and grants made directly in Unity Catalog aren't listed."),
            )
        except Exception as e:  # noqa: BLE001 - no rules loaded, or an unreadable ledger
            logger.warning("Access rules unavailable for %s: %s", full_name, e)
            grants = []
            response["note"] = "Grants couldn't be read for this asset."

    sp_ids = [g["principal"] for g in grants if _principal_type(g["principal"]) == "service_principal"]
    sp_names = _service_principal_names(client, sp_ids) if client is not None and sp_ids else {}
    response["grants"] = describe_access(grants, my_principals, sp_names)
    owner = response["owner"]
    response["you_own_it"] = bool(owner and owner.strip().lower() in {p.strip().lower() for p in my_principals})
    return response
