import asyncio
import logging
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.exceptions import RetryableError
from app.providers.databricks import DatabricksProvider
from app.tools.mcp import tool

logger = logging.getLogger(__name__)

_UC_KINDS = ("catalog", "schema", "table", "view", "metric_view")
# Discover asset types whose domains come from workspace entity tags.
_ENTITY_KINDS = ("dashboard", "genie_space")

_SOURCE_NOTE = {
    "subdomain": "The owner is the business owner of the Discover subdomain this is in ({domain}), as Discover shows it.",
    "domain": "The owner is the business owner of the Discover domain this is in ({domain}), as Discover shows it.",
    "owner_tag": "The owner comes from the data-owner tag on the asset, as Discover shows it.",
}
_OBJECT_OWNER_NOTE = (
    " object_owner is who owns it in Databricks, often a technical account; name the owner above as the "
    "person to contact."
)


class FindOwnerInput(BaseModel):
    object_type: str = Field(..., description="Type of object to check. Supported: 'catalog', 'schema', 'table', 'view', 'metric_view', 'job', 'dashboard', 'notebook', 'genie_space'.")
    object_name: str = Field(..., description="Full name (for catalog/schema/table/view/notebook) or ID (for job/dashboard/genie_space) of the object")


@tool(
    name="find_owner",
    description=(
        "Look up who owns a Databricks object (catalog, schema, table, view, metric_view, job, dashboard, notebook "
        "or genie_space), the same way Discover does: the business owner of its Discover subdomain, else of its "
        "domain, else the data-owner tag, else the Databricks owner. Also returns its approver_group and "
        "access_group tags. Catalog/schema/table lookups use Unity Catalog metadata (BROWSE) and are not a check "
        "of the signed-in user's USE CATALOG grant."
    ),
    args_schema=FindOwnerInput,
    friendly_label="Looking up the owner",
    friendly_completion_label="Found the owner",
    is_lookup=True,
    reuse_in_conversation=True,
)
async def find_owner(object_type: str, object_name: str) -> Dict[str, Any]:
    """
    Finds the owner and relevant tags of a Databricks object.

    The Databricks owner comes from the provider: Unity Catalog lookups read
    ``system.information_schema`` (BROWSE), not the SDK ``*.get`` APIs (those
    require USE CATALOG and would report the *app* identity's grants); jobs,
    dashboards, notebooks and Genie spaces use the workspace SDK. The owner
    reported is then tiered as Discover's is (``discover_owner_detail``).
    """
    try:
        provider = DatabricksProvider(
            host=settings.DATABRICKS_HOST or settings.DATABRICKS_WORKSPACE_URL,
            token=settings.DATABRICKS_TOKEN,
            client_id=settings.DATABRICKS_CLIENT_ID,
            client_secret=settings.DATABRICKS_CLIENT_SECRET,
            config={"warehouse_id": settings.DATABRICKS_WAREHOUSE_ID}
        )
        result = await provider.find_object_owner(object_type, object_name)
    except RetryableError:
        raise
    except Exception as e:
        return {
            "found": False,
            "message": f"Failed to find owner for {object_type} '{object_name}': {str(e)}",
            "object_type": object_type,
            "object_name": object_name
        }
    if not result.get("found"):
        return result
    try:
        return await asyncio.to_thread(_with_discover_owner, result, (object_type or "").lower(), object_name)
    except Exception:
        # Domains are an enrichment: the Databricks owner still answers the question.
        logger.warning("Couldn't resolve the Discover owner of %s %s", object_type, object_name, exc_info=True)
        return result


def _object_owner(value: Any) -> Optional[str]:
    """The provider's owner, or None for its "Unknown (...)" placeholders."""
    text = str(value or "").strip()
    return None if not text or text.lower().startswith("unknown") else text


def _with_discover_owner(result: Dict[str, Any], kind: str, name: str) -> Dict[str, Any]:
    from app.db.session import get_lakebase_session
    from app.services.discover_domains import (
        EMPTY,
        discover_owner_detail,
        load_domain_index,
        uc_object_membership,
        workspace_entity_memberships,
    )

    if kind not in _UC_KINDS and kind not in _ENTITY_KINDS:
        return result
    db = get_lakebase_session()
    try:
        index = load_domain_index(db)
        tags = None
        if kind in _UC_KINDS:
            membership, tags = uc_object_membership(db, index, kind, name)
        else:
            membership = workspace_entity_memberships(index, kind, [name]).get(name, EMPTY)
    finally:
        db.close()

    object_owner = _object_owner(result.get("owner"))
    resolved = discover_owner_detail(object_owner, tags, membership, index)
    if resolved.source in (None, "object_owner"):
        return result
    out = {**result, "owner": resolved.owner, "owner_source": resolved.source}
    if object_owner and object_owner != resolved.owner:
        out["object_owner"] = object_owner
    if resolved.domain is not None:
        label = resolved.domain.tag_key
        out["domain"] = label
        contacts = [o.approver for o in resolved.owner_refs if o.approver]
        if contacts:
            out["owner_contacts"] = contacts
    else:
        label = ""
    out["note"] = _SOURCE_NOTE[resolved.source].format(domain=label) + (
        _OBJECT_OWNER_NOTE if "object_owner" in out else "")
    return out
