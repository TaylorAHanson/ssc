from sqlalchemy import Column, String, Boolean, DateTime
from sqlalchemy.dialects.sqlite import JSON as SQLiteJSON
from sqlalchemy.types import TypeDecorator
import sqlalchemy.types as types
import json
from datetime import datetime
from typing import Optional
from app.db.base import Base

class JSONType(TypeDecorator):
    """Platform-independent JSON type."""
    impl = types.String
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(SQLiteJSON())
        elif dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import JSONB
            return dialect.type_descriptor(JSONB())
        else:
            return dialect.type_descriptor(types.String())

    def process_bind_param(self, value, dialect):
        if dialect.name == "sqlite":
            return json.dumps(value) if value is not None else None
        return value

    def process_result_value(self, value, dialect):
        if dialect.name == "sqlite" and value is not None:
            if isinstance(value, str):
                try:
                    return json.loads(value)
                except json.JSONDecodeError:
                    return value
        return value

class DataAssetModel(Base):
    """
    Model for cached data assets available for discovery.
    """
    __tablename__ = "data_assets"

    id = Column(String, primary_key=True, index=True) # Usually catalog.schema.table
    catalog = Column(String, nullable=False, index=True)
    schema = Column(String, nullable=False, index=True)
    table_name = Column(String, nullable=False, index=True)
    type = Column(String, nullable=False) # Table, View, Model, etc
    description = Column(String, nullable=True)
    owner = Column(String, nullable=True)
    kpis = Column(JSONType, nullable=True) # e.g. [{"name": "Forecast Accuracy", "value": "94.2%"}]
    upstream_tables = Column(JSONType, nullable=True) # e.g. ["catalog.schema.table", ...]
    downstream_dashboards = Column(JSONType, nullable=True) # e.g. [{"id": "...", "name": "...", "type": "dashboard"}]
    legacy_mappings = Column(JSONType, nullable=True) # e.g. [{"dashboard": "...", "status": "Active", "owner": "..."}]
    tags = Column(JSONType, default=list)
    # Tag keys on the asset's catalog, schema and columns, stamped by the sync:
    # {"catalog": [...], "schema": [...], "column": [...]}. Drives the Discover
    # hide-by-tag filter (app/services/discover_visibility.py) and inherited
    # domain membership (app/services/discover_domains.py).
    scope_tag_keys = Column(JSONType, nullable=True)
    certified = Column(Boolean, default=False)
    contract_url = Column(String, nullable=True)
    data_quality = Column(JSONType, nullable=True) # e.g. {"freshness": "99%", ...}
    certification_violations = Column(JSONType, nullable=True) # List of strings explaining why certification failed
    # Full per-rule checklist from the last policy evaluation (OPA rule_results):
    # [{id, description, category, passed, messages}, ...]. Powers the DRY
    # "identical to the Sentinel" checklist view and the exec XLS report.
    certification_rule_results = Column(JSONType, nullable=True)
    # Per-table snapshot from the last policy scan of a data product:
    # [{name, type, exists, certified, failed_rule_count, tags}, ...]. Powers the
    # per-table red/green breakdown in the certification detail view.
    certification_assets = Column(JSONType, nullable=True)
    sla = Column(String, nullable=True)
    # Star-rating signals stamped by the catalog sync (app/services/asset_signals.py):
    # {readers, dashboards, popularity, last_altered, quality, lookback_days, computed_at}.
    # The rating itself is computed when assets are served, so admin weight
    # changes apply without a re-sync (app/services/asset_rating.py).
    rating_signals = Column(JSONType, nullable=True)
    created_at = Column(DateTime, nullable=True)
    last_synced_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    @property
    def effective_owner(self) -> Optional[str]:
        """Accountable data owner resolved from governed tag (DATA_ASSET_OWNER_TAG) or direct owner fallback."""
        from app.services.data_asset_owner import resolve_data_asset_owner
        return resolve_data_asset_owner(self.owner, self.tags)
