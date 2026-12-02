"""
Tool to list available target workspaces for operations.
"""
from typing import Dict, Any
from pydantic import BaseModel
from app.tools.mcp import tool
from app.core.workspaces import get_target_workspace_info as fetch_workspaces

class GetTargetWorkspacesInput(BaseModel):
    pass

@tool(
    name="get_target_workspaces",
    description=(
        "List the few workspaces this app is configured to act on, with the exact host (target_host) and "
        "environment that requests and links need. Instant: reads app settings, not Databricks. The list is "
        "usually in your instructions already, so call it only when a workspace you need isn't there. It is "
        "not every workspace in the account; use list_workspaces for that."
    ),
    args_schema=GetTargetWorkspacesInput,
    reuse_in_conversation=True,
)
def get_target_workspaces() -> Dict[str, Any]:
    """
    Fetch the list of configured target workspaces (no credential resolution).
    """
    workspaces = fetch_workspaces()
    
    workspace_list = []
    for ws in workspaces:
        entry = {
            "name": ws.name,
            "host": ws.host,
            "environment": ws.environment
        }
        if ws.workspace_id:
            entry["workspace_id"] = ws.workspace_id
        if ws.status:
            entry["status"] = ws.status
        workspace_list.append(entry)
        
    return {
        "count": len(workspace_list),
        "workspaces": workspace_list
    }
