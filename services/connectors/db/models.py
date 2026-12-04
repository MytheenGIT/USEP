"""Ingestion's own bookkeeping of sync job executions.

This is distinct from the Sync Cursor Manager (resume position, owned
elsewhere) and the Audit Writer (compliance trail, owned elsewhere): it is
just an operational record of "what did this ingestion service run and
when", useful for the /sync status endpoint and for ops visibility.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from db.base import Base
from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from usep.core.ids import new_id


class SyncRunRecord(Base):
    __tablename__ = "ingestion_sync_runs"

    id: Mapped[uuid.UUID] = mapped_column("isr_id", UUID(as_uuid=True), primary_key=True, default=new_id)
    # Nullable so rows written before tenants were recorded can exist; they never match a tenant query.
    tenant_id: Mapped[uuid.UUID | None] = mapped_column("isr_tenant_id", Uuid, nullable=True, index=True)
    connector_activity_id: Mapped[str | None] = mapped_column("isr_ca_id", String(64), nullable=True, index=True)
    source: Mapped[str] = mapped_column("isr_source", String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column("isr_status", String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column("isr_started_at", DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column("isr_finished_at", DateTime(timezone=True), nullable=False)
    documents_count: Mapped[int] = mapped_column("isr_documents_count", Integer, nullable=False, default=0)
    # JSON object of scope -> cursor after the run.
    cursor: Mapped[str | None] = mapped_column("isr_cursor", Text, nullable=True)
    errors: Mapped[list] = mapped_column("isr_errors", JSON, nullable=False, default=list)


class CursorRow(Base):
    """Resume position per tenant and ``<source>:<scope>:<lane>`` key (``CursorStorePort``)."""

    __tablename__ = "sync_cursor"

    tenant_id: Mapped[uuid.UUID] = mapped_column("sc_tenant_id", Uuid, primary_key=True)
    key: Mapped[str] = mapped_column("sc_key", String(1024), primary_key=True)
    cursor: Mapped[str] = mapped_column("sc_cursor", Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column("sc_updated_at", DateTime(timezone=True), nullable=False)


class QuarantineRow(Base):
    """Objects withheld from the raw store (LLD Table 13). Holds counts and a reason, never the value."""

    __tablename__ = "quarantine_record"

    id: Mapped[uuid.UUID] = mapped_column("qr_id", Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column("qr_tenant_id", Uuid, nullable=False, index=True)
    source: Mapped[str] = mapped_column("qr_source", String(32), nullable=False)
    scope_id: Mapped[str] = mapped_column("qr_scope_id", Text, nullable=False)
    object_type: Mapped[str] = mapped_column("qr_object_type", String(64), nullable=False)
    object_id: Mapped[str] = mapped_column("qr_object_id", String(512), nullable=False)
    reason_code: Mapped[str] = mapped_column("qr_reason_code", String(16), nullable=False)
    detector_counts: Mapped[dict] = mapped_column("qr_detector_counts", JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column("qr_created_at", DateTime(timezone=True), nullable=False)


class AuditLogRow(Base):
    """The audit_log table (see init_usep_schema.sql). The app writes its trail here: each row stores the hash of
    the previous row in its trace, so a changed or removed row breaks the chain. UPDATE and DELETE are blocked by
    a trigger on Postgres. The sheet's own columns (created_by, version, ...) are not mapped here."""

    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column("al_id", Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column("al_tenant_id", Uuid, nullable=False, index=True)
    trace_id: Mapped[uuid.UUID | None] = mapped_column("al_trace_id", Uuid, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column("al_created_at", DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column("al_source", String(32), nullable=False)
    action: Mapped[str] = mapped_column("al_action", String(64), nullable=False)
    status: Mapped[str] = mapped_column("al_status", String(32), nullable=False)
    trace_type_id: Mapped[uuid.UUID | None] = mapped_column("al_trace_type", Uuid, nullable=True)
    details: Mapped[dict] = mapped_column("al_details", JSON, nullable=False, default=dict)
    app_version: Mapped[str] = mapped_column("al_app_version", String(32), nullable=False)
    prev_hash: Mapped[str | None] = mapped_column("al_prev_hash", String(64), nullable=True)
    hash: Mapped[str] = mapped_column("al_hash", String(64), nullable=False)


class SchedulerSettingsRow(Base):
    """The admin's scheduler choices from the Settings page (Settings > Scheduler): whether automatic
    updates are on, and a cron expression per connector. One row per tenant. ``ConsoleScheduler`` runs it."""

    __tablename__ = "console_scheduler_settings"

    tenant_id: Mapped[uuid.UUID] = mapped_column("cs_tenant_id", Uuid, primary_key=True)
    enabled: Mapped[bool] = mapped_column("cs_enabled", nullable=False, default=False)
    cron: Mapped[dict] = mapped_column("cs_cron", JSON, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column("cs_updated_at", DateTime(timezone=True), nullable=False)


class ConsoleConfigurationRow(Base):
    """A connector configuration from the Connectors page: one row each. ``cc_doc`` is the configuration as saved (its
    name, status and connector settings). Tokens are never in it; they are held by the secrets store."""

    __tablename__ = "console_configuration"

    id: Mapped[uuid.UUID] = mapped_column("cc_id", Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column("cc_tenant_id", Uuid, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column("cc_created_at", DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column("cc_status", String(32), nullable=False)
    doc: Mapped[dict] = mapped_column("cc_doc", JSON, nullable=False)


class ConsoleSavedResultRow(Base):
    """What one connector returned for a configuration, so an added or refetched connector can be merged with it."""

    __tablename__ = "console_saved_result"

    configuration_id: Mapped[uuid.UUID] = mapped_column(
        "csr_configuration_id", Uuid, ForeignKey("console_configuration.cc_id", ondelete="CASCADE"), primary_key=True
    )
    source: Mapped[str] = mapped_column("csr_source", String(32), primary_key=True)
    documents: Mapped[list] = mapped_column("csr_documents", JSON, nullable=False)
    saved_at: Mapped[datetime] = mapped_column("csr_saved_at", DateTime(timezone=True), nullable=False)


class ConsoleBlobRow(Base):
    """One file's text read for a configuration (the GitHub blob cache), stored once per blob id."""

    __tablename__ = "console_blob"

    configuration_id: Mapped[uuid.UUID] = mapped_column(
        "cb_configuration_id", Uuid, ForeignKey("console_configuration.cc_id", ondelete="CASCADE"), primary_key=True
    )
    blob_sha: Mapped[str] = mapped_column("cb_blob_sha", String(64), primary_key=True)
    record: Mapped[dict] = mapped_column("cb_record", JSON, nullable=False)


class RunSnapshotRow(Base):
    """The source configuration in effect for one run, so editing it later does not rewrite history."""

    __tablename__ = "run_snapshot"

    connector_activity_id: Mapped[uuid.UUID] = mapped_column("rs_ca_id", Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column("rs_tenant_id", Uuid, nullable=False, index=True)
    source: Mapped[str] = mapped_column("rs_source", String(32), nullable=False)
    taken_at: Mapped[datetime] = mapped_column("rs_taken_at", DateTime(timezone=True), nullable=False)
    config: Mapped[dict] = mapped_column("rs_config", JSON, nullable=False, default=dict)
    config_hash: Mapped[str] = mapped_column("rs_config_hash", String(64), nullable=False)
