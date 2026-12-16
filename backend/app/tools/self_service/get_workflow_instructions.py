"""
Tool to retrieve specific instructions for a workflow.
"""
from typing import Dict, Any
from pydantic import BaseModel, Field
import re
from app.tools.mcp import tool
from app.core.config import settings
from app.core.exceptions import RetryableError

class GetWorkflowInstructionsInput(BaseModel):
    workflow_name: str = Field(..., description="The internal name of the workflow to retrieve instructions for, e.g. 'catalog_schema_table'")

@tool(
    name="get_workflow_instructions",
    description="Fetch step-by-step parameter requirements and validation rules for a specific workflow before invoking execute_workflow.",
    args_schema=GetWorkflowInstructionsInput,
    # The workflow's agent playbook, not something to show the requester.
    hide_result=True,
)
def get_workflow_instructions(workflow_name: str) -> Dict[str, Any]:
    """
    Fetch the instructions for a published, enabled Workflow ("workflows as data").

    The database is the only source. The bundled ``agents/instructions/*.md``
    files are seed data (``WorkflowService.seed_from_filesystem``) and are never
    read here: falling back to them would hand the agent the playbook of a
    workflow an admin has turned off. A disabled, unpublished or unknown key
    returns ``found: False``, and suggestions only name enabled workflows.
    """
    clean_name = re.sub(r'[^a-zA-Z0-9_]', '', workflow_name.replace('.md', ''))

    from app.db.session import get_session_local
    from app.services.workflow_service import WorkflowService

    try:
        db = get_session_local()()
    except Exception as e:  # noqa: BLE001
        raise RetryableError(f"Failed to fetch workflow instructions: {e}")
    try:
        workflow = WorkflowService.get_by_key(db, clean_name, published_only=True)
        if not workflow or not (workflow.instructions_markdown or workflow.graph_spec):
            available = [w.key for w in WorkflowService.list_published(db)]
            matches = [k for k in available if clean_name.lower() in k.lower()]
            if matches:
                hint = f"Did you mean one of these: {', '.join(matches)}?"
            elif available:
                hint = f"Available workflows: {', '.join(available)}."
            else:
                hint = "No workflows are available."
            return {
                "error": (
                    f"Workflow '{workflow_name}' is not available: it doesn't exist, "
                    f"isn't published, or has been turned off. Don't describe it or "
                    f"offer it to the user. {hint}"
                ),
                "found": False,
            }

        from app.workflows.instructions import (
            execution_contract,
            render_instructions_markdown,
            with_canonical_execution,
        )

        if workflow.instructions_markdown and workflow.instructions_markdown.strip():
            base = workflow.instructions_markdown
            source = "workflow"
        else:
            # No-code workflow authored from the visual editor: it has a
            # graph_spec but no hand-written instructions. Derive a
            # baseline from the spec so the agent isn't handed a blank.
            base = render_instructions_markdown(
                workflow.graph_spec or {},
                request_type=workflow.request_type,
                goal=workflow.goal,
            )
            source = "workflow_generated"

        # The ``execute_workflow`` call is ALWAYS (re)derived from the graph
        # so it can't drift from the spec — even if the human prose included
        # a stale/incorrect example, we replace its Execution block with the
        # canonical one. The prose (goal, what to gather) is preserved.
        if workflow.graph_spec:
            instructions = with_canonical_execution(
                base, workflow.graph_spec, request_type=workflow.request_type
            )
            execution = execution_contract(
                workflow.graph_spec, request_type=workflow.request_type
            )
        else:
            instructions = base
            execution = None

        return {
            "workflow": workflow.key,
            "instructions": settings.apply_brand_tokens(instructions),
            "execution": execution,
            "found": True,
            "source": source,
        }
    except RetryableError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RetryableError(f"Failed to fetch workflow instructions: {e}")
    finally:
        db.close()
