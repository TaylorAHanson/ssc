"""A workflow an admin turns off is gone for the assistant, not just hidden.

The bundled ``agents/instructions/*.md`` files only seed the database. Both
``get_workflow_instructions`` and the system prompt's capabilities list used to
fall back to those files when the database didn't return a workflow, so a
turned-off workflow's playbook was still handed to the agent (and turning every
workflow off made the prompt list all of the bundled ones).
"""
from __future__ import annotations

import os
import uuid

import pytest

from app.agents import prompts
from app.db.workflow import WorkflowModel
from app.tools.self_service.get_workflow_instructions import get_workflow_instructions

# A real bundled seed file, so the test proves the file on disk isn't read.
SEEDED_KEY = "github_repo_creation"


class _KeepOpen:
    """A session the code under test may ``close()`` without ending the test's transaction."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


@pytest.fixture
def db(db_session, monkeypatch):
    monkeypatch.setattr("app.db.session.get_session_local", lambda: (lambda: _KeepOpen(db_session)))
    db_session.query(WorkflowModel).delete()
    db_session.flush()
    return db_session


def _add(db, key, *, disabled=False, status="published"):
    db.add(WorkflowModel(
        id=str(uuid.uuid4()),
        key=key,
        name=key.replace("_", " ").title(),
        goal=f"Goal for {key}.",
        instructions_markdown=f"# {key}\n\n**Goal**: Goal for {key}.\n",
        status=status,
        disabled=disabled,
        source="seed",
    ))
    db.flush()


def test_seed_file_still_exists():
    """Guard: the other tests are only meaningful while the seed file is on disk."""
    path = os.path.join(os.path.dirname(prompts.__file__), "instructions", f"{SEEDED_KEY}.md")
    assert os.path.exists(path)


@pytest.mark.asyncio
async def test_disabled_workflow_is_not_found_even_with_a_seed_file(db):
    _add(db, SEEDED_KEY, disabled=True)
    _add(db, "data_access")

    result = await get_workflow_instructions.execute(workflow_name=SEEDED_KEY)

    assert result["found"] is False
    assert "instructions" not in result
    assert "turned off" in result["error"]
    # Suggestions name only enabled workflows.
    assert "data_access" in result["error"]
    assert SEEDED_KEY not in result["error"].split("Available workflows:")[-1]


@pytest.mark.asyncio
async def test_unpublished_workflow_is_not_found(db):
    _add(db, SEEDED_KEY, status="draft")

    result = await get_workflow_instructions.execute(workflow_name=SEEDED_KEY)

    assert result["found"] is False
    assert "No workflows are available" in result["error"]


@pytest.mark.asyncio
async def test_partial_match_suggests_only_enabled_workflows(db):
    _add(db, "github_repo_access")
    _add(db, SEEDED_KEY, disabled=True)

    result = await get_workflow_instructions.execute(workflow_name="github")

    assert result["found"] is False
    assert "Did you mean one of these: github_repo_access?" in result["error"]


@pytest.mark.asyncio
async def test_enabled_workflow_returns_its_database_instructions(db):
    _add(db, SEEDED_KEY)

    result = await get_workflow_instructions.execute(workflow_name=SEEDED_KEY)

    assert result["found"] is True
    assert result["workflow"] == SEEDED_KEY
    assert result["instructions"].startswith(f"# {SEEDED_KEY}")


def test_capabilities_list_skips_disabled_workflows(db):
    _add(db, SEEDED_KEY, disabled=True)
    _add(db, "data_access")

    section = prompts._get_cached_capabilities_section()

    assert "- data_access:" in section
    assert SEEDED_KEY not in section


def test_every_workflow_off_means_no_capabilities_section(db):
    _add(db, SEEDED_KEY, disabled=True)

    assert prompts._get_cached_capabilities_section() == ""
