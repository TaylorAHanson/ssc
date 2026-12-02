"""``browse_unity_catalog``: one live Unity Catalog listing, its level picked from the names given."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.exceptions import RetryableError
from app.tools.self_service.browse_unity_catalog import browse_unity_catalog


def _enum(value):
    return NS(value=value)


def _catalog(name, comment=None, catalog_type="MANAGED_CATALOG"):
    return NS(name=name, comment=comment, owner="o", catalog_type=_enum(catalog_type), properties=None)


def _schema(name, comment=None):
    return NS(name=name, comment=comment, catalog_name="main", owner="o", properties=None)


def _table(name, comment=None, table_type="MANAGED"):
    return NS(name=name, comment=comment, table_type=_enum(table_type), catalog_name="main",
              schema_name="default", owner="owner", properties=None)


def _volume(name):
    return NS(name=name, catalog_name="main", schema_name="default", volume_type=_enum("MANAGED"),
              storage_location="s3://x", comment=None, owner="o")


@pytest.fixture
def provider():
    # The tool resolves its Unity Catalog connection through uc_client_for, which returns
    # (provider, client) bound to the caller's identity. Patching that seam keeps the
    # tests free of workspace config and creds.
    p = MagicMock()
    p.execute_sql = AsyncMock(return_value={"rows": []})
    with patch("app.core.workspaces.uc_client_for", return_value=(p, p.client)):
        yield p


def test_schema_needs_no_workspace_host():
    props = browse_unity_catalog.input_schema.get("properties", {})
    assert "target_host" not in props
    assert {"catalog_name", "schema_name", "name_pattern", "object_type", "include_columns"} <= set(props)
    assert not browse_unity_catalog.input_schema.get("required")


@pytest.mark.asyncio
async def test_no_catalog_lists_catalogs(provider):
    provider.client.catalogs.list.return_value = [
        _catalog("main", "Main catalog"), _catalog("samples", catalog_type="SYSTEM_CATALOG"), _catalog("dev_x")]

    result = await browse_unity_catalog.execute()
    assert result["level"] == "catalogs" and result["count"] == 3
    assert result["catalogs"][0] == {"name": "main", "comment": "Main catalog", "catalog_type": "MANAGED_CATALOG",
                                     "owner": "o", "properties": {}}
    assert result["catalogs"][1]["comment"] == "No description provided"

    filtered = await browse_unity_catalog.execute(name_pattern="*DEV*")
    assert [c["name"] for c in filtered["catalogs"]] == ["dev_x"]


@pytest.mark.asyncio
async def test_a_catalog_lists_its_schemas(provider):
    provider.client.schemas.list.return_value = [_schema("schema1", "comment1"), _schema("schema2")]

    result = await browse_unity_catalog.execute(catalog_name="main")
    assert result["level"] == "schemas" and result["count"] == 2
    assert result["schemas"][0]["name"] == "schema1"
    provider.client.schemas.list.assert_called_with(catalog_name="main")


@pytest.mark.asyncio
async def test_a_schema_lists_its_tables(provider):
    provider.client.tables.list.return_value = [_table("table1", "c1"), _table("view1", "c2", "VIEW")]

    result = await browse_unity_catalog.execute(catalog_name="main", schema_name="default")
    assert result["level"] == "tables" and result["count"] == 2
    assert result["tables"][1]["table_type"] == "VIEW"
    provider.client.tables.list.assert_called_with(catalog_name="main", schema_name="default")


@pytest.mark.asyncio
async def test_volumes_are_listed_when_asked(provider):
    provider.client.volumes.list.return_value = [_volume("raw_files"), _volume("exports")]

    result = await browse_unity_catalog.execute(catalog_name="main", schema_name="default",
                                                object_type="volumes", name_pattern="raw*")
    assert result["level"] == "volumes"
    assert [v["name"] for v in result["volumes"]] == ["raw_files"]
    provider.client.tables.list.assert_not_called()


@pytest.mark.asyncio
async def test_a_dotted_name_is_split(provider):
    provider.client.tables.list.return_value = [_table("orders"), _table("returns")]

    result = await browse_unity_catalog.execute(catalog_name="main.default.orders")
    assert [t["name"] for t in result["tables"]] == ["orders"]
    provider.client.tables.list.assert_called_with(catalog_name="main", schema_name="default")


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"catalog_name": "main.default", "schema_name": "orders"},           # the schema field held the table
    {"catalog_name": "main.default", "schema_name": "orders", "name_pattern": "orders"},
    {"catalog_name": "main", "schema_name": "default.orders"},
    {"catalog_name": "`main`.`default`.`orders`"},
])
async def test_names_split_across_fields_still_find_the_table(provider, kwargs):
    provider.client.tables.list.return_value = [_table("orders"), _table("returns")]
    result = await browse_unity_catalog.execute(**kwargs)
    assert [t["name"] for t in result["tables"]] == ["orders"]
    provider.client.tables.list.assert_called_with(catalog_name="main", schema_name="default")


@pytest.mark.asyncio
async def test_a_schema_without_its_catalog_is_refused(provider):
    result = await browse_unity_catalog.execute(schema_name="default")
    assert "catalog_name" in result["error"]


@pytest.mark.asyncio
async def test_an_unknown_object_type_is_refused(provider):
    result = await browse_unity_catalog.execute(catalog_name="main", schema_name="default", object_type="models")
    assert "Invalid arguments" in result["error"]


@pytest.mark.asyncio
async def test_tags_are_attached_to_the_owning_table(provider):
    provider.client.tables.list.return_value = [_table("table1"), _table("table2")]
    provider.execute_sql.return_value = {"rows": [
        {"table_name": "table1", "tag_name": "pii", "tag_value": "true"},
        {"table_name": "table1", "tag_name": "tier", "tag_value": "gold"},
    ]}

    result = await browse_unity_catalog.execute(catalog_name="main", schema_name="default")
    assert result["tables"][0]["tags"] == {"pii": "true", "tier": "gold"}
    assert result["tables"][1]["tags"] == {}


@pytest.mark.asyncio
async def test_tag_lookup_failure_does_not_fail_the_listing(provider):
    """Tags come from a separate system-table query the caller may not be able to read;
    losing them must not cost the whole listing."""
    provider.client.tables.list.return_value = [_table("table1")]
    provider.execute_sql.side_effect = Exception("PERMISSION_DENIED on system.information_schema")

    result = await browse_unity_catalog.execute(catalog_name="main", schema_name="default")
    assert result["count"] == 1 and result["tables"][0]["tags"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs, api, message", [
    ({}, "catalogs", "Failed to fetch catalog list"),
    ({"catalog_name": "main"}, "schemas", "Failed to fetch schema list"),
    ({"catalog_name": "main", "schema_name": "s", "object_type": "volumes"}, "volumes", "Failed to fetch volume list"),
])
async def test_sdk_errors_are_retryable(provider, kwargs, api, message):
    getattr(provider.client, api).list.side_effect = Exception("SDK Error")
    with pytest.raises(RetryableError, match=message):
        await browse_unity_catalog.execute(**kwargs)
