"""Data claim workflow tools (the ``data_claim`` graph: "Claim this data" / "Release claim" in Discover).

Thin wrappers over ``app.services.discover_claims``. Each reads the request by
``_request_id`` (injected by the ToolExecutor); the record and owner steps work
only from the claim prepared and stored on the request, never from their arguments.
"""
import asyncio
from typing import Any, Dict

from app.tools.mcp import tool


@tool(
    name="prepare_data_claim",
    # Stores the prepared claim on the request row, but changes no tags or owners.
    side_effect_class="read",
    friendly_label="Checking the claim",
    friendly_completion_label="Checked the claim",
    description=(
        "Re-check a data claim or release filed from the catalog page against what is true now: the asset "
        "is still outside a subdomain (claim) or still carries the subdomain tag itself (release), the "
        "subdomain is still the requester's or has no owner, and no tag policy blocks the change. Stores the "
        "checked claim on the request. Returns domain_approval_needed and domain_approvers (the parent "
        "domain's business owners), sensitive and governance_approvers, owner_change_needed (the subdomain "
        "has no business owner, so approving makes the requester one) and report_markdown for approvers."
    ),
)
async def prepare_data_claim(**kwargs) -> Dict[str, Any]:
    from app.services import discover_claims

    return await asyncio.to_thread(discover_claims.prepare_step, kwargs.get("_request_id"))


@tool(
    name="record_data_claim",
    side_effect_class="app_write",
    friendly_label="Recording the claim",
    friendly_completion_label="Recorded the claim",
    description=(
        "Write the approved claim (add the subdomain's key-only tag to the asset) or release (remove it) "
        "into the metadata desired state; the metadata reconciler applies it to Unity Catalog. Tag policies "
        "are checked again. Idempotent per request."
    ),
)
async def record_data_claim(**kwargs) -> Dict[str, Any]:
    from app.services import discover_claims

    return await asyncio.to_thread(discover_claims.record_step, kwargs.get("_request_id"))


@tool(
    name="set_subdomain_owner",
    # Changes who owns a Databricks Discover subdomain, as the governance service principal.
    side_effect_class="membership",
    friendly_label="Setting the subdomain owner",
    friendly_completion_label="Set the subdomain owner",
    description=(
        "For an approved claim into a subdomain with no business owner, add the requester as its business "
        "owner through the Databricks Domains API. Never removes an owner. Returns needs_manual when the API "
        "call fails (for example the service principal can't manage domains), so a manual task can follow."
    ),
)
async def set_subdomain_owner(**kwargs) -> Dict[str, Any]:
    from app.services import discover_claims

    return await asyncio.to_thread(discover_claims.set_owner_step, kwargs.get("_request_id"))
