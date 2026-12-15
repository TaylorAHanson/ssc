from sqlalchemy import Column, String, DateTime, ForeignKey
from sqlalchemy.sql import func
from app.db.base import Base

class EnforcementAuditModel(Base):
    __tablename__ = "enforcement_audit"

    id = Column(String, primary_key=True, index=True)
    request_id = Column(String, ForeignKey("requests.id", ondelete="CASCADE"), index=True, nullable=False)
    resource_id = Column(String, index=True, nullable=False)
    resource_type = Column(String, nullable=False)
    # Workspace the resource lives in (multi-workspace scans). Nullable for rows
    # written before multi-workspace support / for the app's home workspace.
    # Included in the immediate-HIGH dedup key so the same resource_id in two
    # workspaces is treated as two distinct findings (Databricks job IDs /
    # notebook paths / app names are not unique across workspaces).
    workspace = Column(String, index=True, nullable=True)
    policy_name = Column(String, nullable=False)
    severity = Column(String, nullable=False)
    intended_action = Column(String, nullable=False)
    executed_action = Column(String, nullable=False)
    reason = Column(String, nullable=True)
    # Who the owner notice for an automated action went to (comma-separated),
    # resolved creator -> technical-contact tag. Blank when no notice was sent.
    # Also decides who may open the notice in chat (explain_policy_violation).
    notified_to = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
