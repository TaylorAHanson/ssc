"""
API v1 routes.
"""
from fastapi import APIRouter
from app.api.v1 import requests, agent, approvals, content, delegations, branding, callbacks, roles, reports, github, training, allowlist, data_assets, data_contracts, odps, system, context_catalog, feedback, workflows, tool_registry, skills, settings, governance, legacy_dashboards, preview_features, rbac, metadata, metadata_selftest, pins, workspaces

router = APIRouter()

# Include sub-routers
router.include_router(system.router, prefix="/system", tags=["system"])
router.include_router(requests.router, prefix="/requests", tags=["requests"])
router.include_router(agent.router, prefix="/agent", tags=["agent"])
# Poll endpoints for asynchronous agent tools (Genie, etc.). Mounted at
# /agent/poll/* so they're discoverable next to the conversation routes.
router.include_router(approvals.router, prefix="/approvals", tags=["approvals"])
router.include_router(delegations.router, prefix="/delegations", tags=["delegations"])
router.include_router(roles.router, prefix="/roles", tags=["roles"])
router.include_router(content.router, prefix="/content", tags=["content"])
router.include_router(branding.router, prefix="/branding", tags=["branding"])
router.include_router(callbacks.router, prefix="/callbacks/terraform", tags=["callbacks"])
router.include_router(reports.router, prefix="/reports", tags=["reports"])
router.include_router(github.router, prefix="/github", tags=["github"])
router.include_router(training.router, prefix="/training", tags=["training"])
router.include_router(allowlist.router, prefix="/allowlist", tags=["allowlist"])
router.include_router(data_assets.router, prefix="/data-assets", tags=["data-assets"])
router.include_router(legacy_dashboards.router, prefix="/legacy-dashboards", tags=["legacy-dashboards"])
router.include_router(data_contracts.router, prefix="/data-contracts", tags=["data-contracts"])
router.include_router(odps.router, prefix="/odps", tags=["odps"])
router.include_router(context_catalog.router, prefix="/context", tags=["context-catalog"])
from app.api.v1 import context_catalog_staleness  # noqa: E402
router.include_router(context_catalog_staleness.router, prefix="/context", tags=["context-catalog"])
from app.api.v1 import context_catalog_review  # noqa: E402
router.include_router(context_catalog_review.router, prefix="/context", tags=["context-catalog"])
from app.api.v1 import context_catalog_git  # noqa: E402
router.include_router(context_catalog_git.router, prefix="/context/git", tags=["context-catalog"])
router.include_router(feedback.router, prefix="/feedback", tags=["feedback"])
from app.api.v1 import client_events  # noqa: E402
router.include_router(client_events.router, prefix="/client-events", tags=["client-events"])
router.include_router(workflows.router, prefix="/workflows", tags=["workflows"])
router.include_router(tool_registry.router, prefix="/tool-registry", tags=["tool-registry"])
router.include_router(skills.router, prefix="/skills", tags=["skills"])
router.include_router(settings.router, prefix="/settings", tags=["settings"])
router.include_router(governance.router, prefix="/governance", tags=["governance"])
router.include_router(preview_features.router, prefix="/preview-features", tags=["preview-features"])
router.include_router(rbac.router, prefix="/rbac", tags=["rbac"])
router.include_router(metadata_selftest.router, prefix="/metadata/selftest", tags=["metadata"])
router.include_router(metadata.router, prefix="/metadata", tags=["metadata"])
router.include_router(pins.router, prefix="/pins", tags=["pins"])
router.include_router(workspaces.router, prefix="/workspaces", tags=["workspaces"])
# Dev/Test routes
from app.api.v1 import dev
router.include_router(dev.router, prefix="/dev", tags=["dev"])

