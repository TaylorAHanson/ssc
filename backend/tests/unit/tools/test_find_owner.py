import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from app.tools.self_service.find_owner import find_owner
from app.core.exceptions import RetryableError

class _Session:
    """The test session, kept open when the tool closes its own."""

    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def close(self):
        pass


@pytest.fixture
def mock_provider(db_session):
    with patch("app.tools.self_service.find_owner.DatabricksProvider") as MockProvider, \
            patch("app.db.session.get_lakebase_session", return_value=_Session(db_session)):
        mock_instance = AsyncMock()
        # Mock the find_object_owner method since that's what find_owner now calls
        mock_instance.find_object_owner = AsyncMock()
        MockProvider.return_value = mock_instance
        yield mock_instance

@pytest.mark.asyncio
async def test_find_owner_catalog_found(mock_provider):
    # Mock the find_object_owner response
    mock_provider.find_object_owner.return_value = {
        "found": True,
        "owner": "user@example.com",
        "object_type": "catalog",
        "object_name": "main"
    }

    result = await find_owner.execute(object_type="catalog", object_name="main")

    assert result["found"] is True
    assert result["owner"] == "user@example.com"
    assert result["object_type"] == "catalog"
    mock_provider.find_object_owner.assert_called_with("catalog", "main")

@pytest.mark.asyncio
async def test_find_owner_table_found(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": True,
        "owner": "admin@example.com",
        "object_type": "table",
        "object_name": "main.schema.table1"
    }

    result = await find_owner.execute(object_type="table", object_name="main.schema.table1")

    assert result["found"] is True
    assert result["owner"] == "admin@example.com"
    mock_provider.find_object_owner.assert_called_with("table", "main.schema.table1")

@pytest.mark.asyncio
async def test_find_owner_not_found(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": False,
        "message": "Catalog not found"
    }

    result = await find_owner.execute(object_type="catalog", object_name="missing_cat")

    assert result["found"] is False
    assert "Catalog not found" in result["message"]

@pytest.mark.asyncio
async def test_find_owner_job_found(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": True,
        "owner": "job_creator@example.com",
        "object_type": "job",
        "object_name": "1234"
    }

    result = await find_owner.execute(object_type="job", object_name="1234")

    assert result["found"] is True
    assert result["owner"] == "job_creator@example.com"
    assert result["object_type"] == "job"
    mock_provider.find_object_owner.assert_called_with("job", "1234")

@pytest.mark.asyncio
async def test_find_owner_dashboard_found(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": True,
        "owner": "Unknown (Dashboard found)",
        "object_type": "dashboard",
        "object_name": "dash_id"
    }

    result = await find_owner.execute(object_type="dashboard", object_name="dash_id")

    assert result["found"] is True
    assert "Unknown" in result["owner"]
    assert result["object_type"] == "dashboard"
    mock_provider.find_object_owner.assert_called_with("dashboard", "dash_id")

@pytest.mark.asyncio
async def test_find_owner_notebook_user_path(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": True,
        "owner": "alice@example.com",
        "object_type": "notebook",
        "object_name": "/Users/alice@example.com/MyNotebook"
    }

    result = await find_owner.execute(object_type="notebook", object_name="/Users/alice@example.com/MyNotebook")

    assert result["found"] is True
    assert result["owner"] == "alice@example.com"
    assert result["object_type"] == "notebook"

@pytest.mark.asyncio
async def test_find_owner_notebook_shared_path(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": True,
        "owner": "Unknown (shared path)",
        "object_type": "notebook",
        "object_name": "/Shared/MyNotebook",
        "message": "Notebook found at shared path, owner could not be determined."
    }

    result = await find_owner.execute(object_type="notebook", object_name="/Shared/MyNotebook")

    assert result["found"] is True
    assert "Unknown" in result["owner"]
    assert "shared path" in result["message"]

@pytest.mark.asyncio
async def test_find_owner_genie_found(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": True,
        "owner": "Unknown (Genie space found)",
        "object_type": "genie_space",
        "object_name": "space_id"
    }

    result = await find_owner.execute(object_type="genie_space", object_name="space_id")

    assert result["found"] is True
    assert "Unknown" in result["owner"]
    assert result["object_type"] == "genie_space"

@pytest.mark.asyncio
async def test_find_owner_job_error(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": False,
        "message": "Job not found: Not found"
    }

    result = await find_owner.execute(object_type="job", object_name="999")

    assert result["found"] is False
    assert "Job not found" in result["message"]

@pytest.mark.asyncio
async def test_find_owner_unsupported_type_fail_msg(mock_provider):
    mock_provider.find_object_owner.return_value = {
        "found": False,
        "message": "Object type 'weird_type' is not yet implemented."
    }

    result = await find_owner.execute(object_type="weird_type", object_name="foo")

    assert result["found"] is False
    assert "not yet implemented" in result["message"]


# --- the owner Discover shows: subdomain, then domain, then the data-owner tag, then Databricks' owner ---

def _owner(name, email=None, kind="user", pid=1):
    return {"id": pid, "name": name, "email": email, "kind": kind}


def _domains(db, supplychain=(), procurement=()):
    from tests.factories.discover_domain_factory import add_domain

    sc = add_domain(db, "supplychain", id="sc", business_owners=list(supplychain))
    add_domain(db, "supplychain/procurement", parent=sc, id="sc-proc", business_owners=list(procurement))


def _uc(owner="sp-1234", **extra):
    return {"found": True, "owner": owner, "object_type": "table", "object_name": "c.s.t", **extra}


@pytest.mark.asyncio
async def test_table_owner_is_its_subdomains_business_owner(mock_provider, db_session):
    from app.db.data_asset import DataAssetModel

    _domains(db_session, supplychain=[_owner("Dana Domain", "dana@example.com")],
             procurement=[_owner("Sam Sub", "sam@example.com"), _owner("Buyers", kind="group", pid=2)])
    db_session.add(DataAssetModel(id="c.s.t", catalog="c", schema="s", table_name="t", type="MANAGED",
                                  tags=["supplychain/procurement"]))
    db_session.flush()
    mock_provider.find_object_owner.return_value = _uc(approver_group="approvers")

    result = await find_owner.execute(object_type="table", object_name="c.s.t")

    assert result["owner"] == "Sam Sub, Buyers"
    assert result["owner_source"] == "subdomain"
    assert result["domain"] == "supplychain/procurement"
    assert result["owner_contacts"] == ["sam@example.com", "Buyers"]
    assert result["object_owner"] == "sp-1234"
    assert result["approver_group"] == "approvers"


@pytest.mark.asyncio
async def test_schema_takes_the_domain_from_the_cached_scope_tags(mock_provider, db_session):
    from app.db.data_asset import DataAssetModel

    _domains(db_session, supplychain=[_owner("Dana Domain", "dana@example.com")])
    db_session.add(DataAssetModel(id="c.s.x", catalog="c", schema="s", table_name="x", type="MANAGED",
                                  scope_tag_keys={"catalog": [], "schema": ["supplychain"], "column": []}))
    db_session.flush()
    mock_provider.find_object_owner.return_value = _uc(object_type="schema", object_name="c.s")

    result = await find_owner.execute(object_type="schema", object_name="c.s")
    assert (result["owner"], result["owner_source"]) == ("Dana Domain", "domain")

    # The catalog isn't tagged itself, so it keeps its Databricks owner.
    mock_provider.find_object_owner.return_value = _uc(object_type="catalog", object_name="c")
    catalog = await find_owner.execute(object_type="catalog", object_name="c")
    assert catalog["owner"] == "sp-1234" and "owner_source" not in catalog


@pytest.mark.asyncio
async def test_data_owner_tag_beats_the_databricks_owner(mock_provider, db_session):
    from app.db.data_asset import DataAssetModel

    db_session.add(DataAssetModel(id="c.s.t", catalog="c", schema="s", table_name="t", type="MANAGED",
                                  tags=["data_owner=Planning Team"]))
    db_session.flush()
    mock_provider.find_object_owner.return_value = _uc()

    # No Discover domains read yet: the tag still names the owner.
    result = await find_owner.execute(object_type="table", object_name="C.S.T")
    assert (result["owner"], result["owner_source"], result["object_owner"]) == (
        "Planning Team", "owner_tag", "sp-1234")


@pytest.mark.asyncio
async def test_dashboard_owner_comes_from_its_domain_tags(mock_provider, db_session):
    _domains(db_session, supplychain=[_owner("Dana Domain", "dana@example.com")])
    db_session.flush()
    mock_provider.find_object_owner.return_value = {
        "found": True, "owner": "Unknown (Dashboard found)", "object_type": "dashboard", "object_name": "d1"}

    with patch("app.services.discover_domains.workspace_entity_tag_keys",
               return_value={"d1": frozenset({"supplychain"})}):
        result = await find_owner.execute(object_type="dashboard", object_name="d1")

    assert (result["owner"], result["owner_source"]) == ("Dana Domain", "domain")
    assert "object_owner" not in result  # "Unknown (...)" isn't an owner


@pytest.mark.asyncio
async def test_a_failing_domain_lookup_keeps_the_databricks_owner(mock_provider):
    mock_provider.find_object_owner.return_value = _uc()
    with patch("app.services.discover_domains.load_domain_index", side_effect=RuntimeError("db down")):
        result = await find_owner.execute(object_type="table", object_name="c.s.t")
    assert result["owner"] == "sp-1234" and "owner_source" not in result
