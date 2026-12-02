"""Every code-defined tool has a Tool Registry section, so none lands under "Other"."""
from app.services.tool_categories import MCP, ORDER, OTHER, TOOL_CATEGORY, category_for
from app.tools import catalog


def test_every_code_defined_tool_is_categorised():
    missing = sorted(name for name, _tool, _origin in catalog.all_tools() if name not in TOOL_CATEGORY)
    assert not missing, f"Add these tools to app/services/tool_categories.py: {missing}"


def test_no_category_names_a_tool_that_no_longer_exists():
    known = {name for name, _tool, _origin in catalog.all_tools()}
    assert not sorted(set(TOOL_CATEGORY) - known)


def test_each_category_is_in_the_page_order():
    assert set(TOOL_CATEGORY.values()) <= set(ORDER)


def test_mcp_and_unknown_tools():
    assert category_for("anything", "mcp") == MCP
    assert category_for("brand_new_tool", "local") == OTHER
    assert category_for("find_access", "local") == "Access & identity"
