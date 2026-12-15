"""Categories that group the Tool Registry page, so a hundred tools read as a dozen sections.

Each code-defined tool is named here; ``tests/unit/services/test_tool_categories.py``
fails when a new tool isn't, so the page never grows an "Other" pile. Tools
discovered from an MCP source are "MCP"; the page groups those by their source.
"""
from typing import Dict, Optional, Tuple

DATA = "Data & catalog"
KNOWLEDGE = "Knowledge & docs"
ACCESS = "Access & identity"
REQUESTS = "Requests & approvals"
WORKSPACES = "Workspaces & infrastructure"
GITHUB = "GitHub"
GOVERNANCE = "Governance & metadata"
PREVIEWS = "Preview features"
AUTOMATION = "Jobs & automation"
AUTHORING = "Workflow authoring"
OTHER = "Other"
MCP = "MCP"

# Display order on the page; MCP sources follow, then "Other".
ORDER: Tuple[str, ...] = (
    DATA, KNOWLEDGE, ACCESS, REQUESTS, WORKSPACES, GITHUB, GOVERNANCE, PREVIEWS, AUTOMATION, AUTHORING,
)

_BY_CATEGORY: Dict[str, Tuple[str, ...]] = {
    DATA: (
        "search_data_assets", "browse_unity_catalog", "find_owner", "run_sql", "render_chart",
    ),
    KNOWLEDGE: (
        "search_context_catalog", "get_context_document", "search_databricks_docs",
        "get_learning_resources", "check_training_status",
    ),
    ACCESS: (
        "find_access", "check_my_access", "check_resource_access", "preview_access_change", "search_user_entitlements",
        "group_lookup", "member_lookup", "get_user_context", "does_service_principal_exist",
        "rbac_prepare_access_change", "record_access_change", "add_group_membership",
    ),
    REQUESTS: (
        "execute_workflow", "get_workflow_instructions", "check_duplicate_requests", "search_requests",
        "search_events", "check_provisioning_status", "submit_feedback",
        "send_notification",
    ),
    WORKSPACES: (
        "get_target_workspaces", "list_workspaces", "ping_url", "check_workspace_path",
        "get_credential_list", "create_service_principal", "create_uc_object", "terraform_plan",
        "terraform_apply", "terramate_check_status", "terramate_poll_status", "terramate_provision",
    ),
    GITHUB: (
        "check_github_repo", "check_github_user", "list_github_teams", "list_github_templates",
        "request_github_access", "github_add_team_members", "github_create_repo", "github_create_team",
        "github_grant_team_repo", "github_set_permissions",
    ),
    GOVERNANCE: (
        "get_metadata", "search_metadata", "preview_metadata_change", "submit_metadata_change",
        "prepare_metadata_change", "record_metadata_change", "prepare_data_claim", "record_data_claim",
        "set_subdomain_owner", "draft_odcs_contract", "draft_odps_document", "evaluate_policy",
        "check_allowlist_status", "update_allowlist", "sentinel_discover", "sentinel_enforce", "sentinel_notify",
        "explain_policy_violation", "get_governance_policy",
    ),
    PREVIEWS: (
        "find_preview_features", "assess_preview_feature", "set_preview_setting", "set_preview_target_status",
        "verify_preview_setting",
    ),
    AUTOMATION: (
        "execute_report", "run_notebook_job", "review_databricks_app_code",
    ),
    AUTHORING: (
        "evaluate_workflow_spec", "get_workflow", "list_workflow_building_blocks", "list_workflow_tests",
        "preview_workflow_spec", "publish_workflow", "research_workflow_context", "run_workflow_tests",
        "save_workflow_draft", "save_workflow_tests", "search_similar_workflows", "validate_workflow_spec",
        "get_skill", "list_skills",
    ),
}

TOOL_CATEGORY: Dict[str, str] = {name: cat for cat, names in _BY_CATEGORY.items() for name in names}


def category_for(tool_name: str, origin: Optional[str] = None) -> str:
    """The section a registry row is shown in: "MCP" for a discovered tool, else its category, else "Other"."""
    if origin == "mcp":
        return MCP
    return TOOL_CATEGORY.get(tool_name, OTHER)
