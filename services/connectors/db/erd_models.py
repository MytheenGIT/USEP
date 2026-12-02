"""The ingestion data model as drawn in the team's ERD (integer ids, foreign keys as drawn).

These tables sit beside the bookkeeping tables in db/models.py (ingestion_sync_runs, raw_object, ...). A sync run
writes one `connector_activity` row through db/erd_store.py. Tokens and passwords are never written by this module.
"""

from __future__ import annotations

from datetime import datetime

from db.base import Base
from sqlalchemy import JSON, BigInteger, CheckConstraint, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column


class Avatar(Base):
    __tablename__ = "avatar"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    avatar: Mapped[str] = mapped_column(Text, nullable=False)


class Tenant(Base):
    __tablename__ = "tenant"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    t_name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)  # the tenant UUID in this service
    t_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    t_website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    t_logo: Mapped[str | None] = mapped_column(Text, nullable=True)


class Role(Base):
    __tablename__ = "role"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    role_type: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)  # ADMIN


class Users(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_firstname: Mapped[str] = mapped_column(String(100), nullable=False)
    user_lastname: Mapped[str] = mapped_column(String(100), nullable=False)
    user_image: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_tenant_id: Mapped[int] = mapped_column(ForeignKey("tenant.id"), nullable=False)
    user_email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    user_phone_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    user_theme: Mapped[str] = mapped_column(String(10), nullable=False, default="system")
    user_role: Mapped[int] = mapped_column(ForeignKey("role.id"), nullable=False)
    user_password: Mapped[str] = mapped_column(Text, nullable=False)  # a one-way hash, never a reversible value

    __table_args__ = (CheckConstraint("user_theme IN ('dark', 'light', 'system')", name="ck_users_theme"),)


class Status(Base):
    __tablename__ = "status"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)  # PASSED, FAILED, IN_PROGRESS
    name: Mapped[str] = mapped_column(String(50), nullable=False)


class ConnectorType(Base):
    __tablename__ = "connector_type"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)  # JIRA, CONFLUENCE, ...
    name: Mapped[str] = mapped_column(String(60), nullable=False)  # the label shown in the UI


class Connector(Base):
    __tablename__ = "connector"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    connector_status_name: Mapped[str | None] = mapped_column(ForeignKey("status.type"), nullable=True)
    connector_type_id: Mapped[int] = mapped_column(ForeignKey("connector_type.id"), nullable=False)
    connector_password: Mapped[str | None] = mapped_column(Text, nullable=True)  # see the note in erd_store.py
    connector_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    connector_project_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    connector_query: Mapped[str | None] = mapped_column(Text, nullable=True)
    connector_user_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    connector_repo_list: Mapped[list | None] = mapped_column(JSON, nullable=True)
    connector_tenant_id: Mapped[int] = mapped_column(ForeignKey("tenant.id"), nullable=False)


class ConnectorActivity(Base):
    __tablename__ = "connector_activity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    connector_id: Mapped[int] = mapped_column(ForeignKey("connector.id"), nullable=False, index=True)
    connector_activity_start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    connector_activity_endtime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    connector_activity_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    connector_activity_hash_key: Mapped[str | None] = mapped_column(String(128), nullable=True)  # S3 content hash
    connector_activity_status_name: Mapped[str] = mapped_column(ForeignKey("status.type"), nullable=False)
    connector_activity_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    connector_activity_executed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class ConfigType(Base):
    __tablename__ = "config_type"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    config_type: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)  # INGESTION, LLM, DATA
    config_type_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_type_field: Mapped[str | None] = mapped_column(String(100), nullable=True)


class Configuration(Base):
    __tablename__ = "configuration"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    configuration_connector_id: Mapped[int | None] = mapped_column(ForeignKey("connector.id"), nullable=True)
    configuration_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    configuration_config_type_field_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    configuration_config_type_field: Mapped[int | None] = mapped_column(ForeignKey("config_type.id"), nullable=True)


class ScheduleType(Base):
    __tablename__ = "schedule_type"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    st_type: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)  # FULL DATA INGESTION, DELTA INGESTION


class Schedule(Base):
    __tablename__ = "schedule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scheduler_configuration_id: Mapped[int | None] = mapped_column(ForeignKey("configuration.id"), nullable=True)
    scheduler_configuration_id_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduler_st_type: Mapped[int | None] = mapped_column(ForeignKey("schedule_type.id"), nullable=True)


class TraceType(Base):
    __tablename__ = "trace_type"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(60), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)


class AuditLog(Base):
    """The ERD's audit table. Not written by the audit trail yet. Append-only, so it has no update columns."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenant.id"), nullable=False)
    trace_type: Mapped[int | None] = mapped_column(ForeignKey("trace_type.id"), nullable=True)
    trace_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
