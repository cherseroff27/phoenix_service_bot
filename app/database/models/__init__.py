"""ORM models for the Phoenix Service MVP."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index,
    Integer, Numeric, String, Text, Uuid, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("telegram_id > 0", name="telegram_id_positive"),
        CheckConstraint("phone ~ '^7[0-9]{10}$'", name="phone_format"),
        CheckConstraint("phone_source IN ('manual', 'telegram_contact')", name="phone_source"),
        CheckConstraint("length(btrim(full_name)) >= 3", name="full_name_length"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    full_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str] = mapped_column(String(11))
    phone_source: Mapped[str] = mapped_column(String(20), server_default="manual")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class Employee(TimestampMixin, Base):
    __tablename__ = "employees"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'dispatcher', 'executor')", name="role"),
        CheckConstraint("phone IS NULL OR phone ~ '^7[0-9]{10}$'", name="phone_format"),
        CheckConstraint("telegram_id IS NULL OR telegram_id > 0", name="telegram_id_positive"),
        CheckConstraint(
            "(role = 'executor' AND login IS NULL AND password_hash IS NULL) OR "
            "(role IN ('admin', 'dispatcher') AND login IS NOT NULL AND password_hash IS NOT NULL)",
            name="web_credentials",
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(11))
    role: Mapped[str] = mapped_column(String(20))
    specialization: Mapped[str | None] = mapped_column(String(250))
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    login: Mapped[str | None] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class StaffSession(Base):
    __tablename__ = "staff_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ServiceCategory(TimestampMixin, Base):
    __tablename__ = "service_categories"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class Service(TimestampMixin, Base):
    __tablename__ = "services"
    __table_args__ = (
        CheckConstraint("price IS NULL OR price >= 0", name="price_nonnegative"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("service_categories.id", ondelete="RESTRICT"), index=True)
    code: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, server_default="")
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    price_unit: Mapped[str | None] = mapped_column(String(100))
    image_url: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class RequestStatus(Base):
    __tablename__ = "request_statuses"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(allowed_transitions) = 'array'", name="transitions_array"),
        Index("uq_request_statuses_initial", "is_initial", unique=True,
              postgresql_where=text("is_initial")),
    )
    code: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    allowed_transitions: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    is_initial: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_terminal: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    requires_reason: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")


class ServiceRequest(TimestampMixin, Base):
    __tablename__ = "requests"
    __table_args__ = (
        CheckConstraint("priority IN ('urgent', 'normal')", name="priority"),
        CheckConstraint("urgent_call_fee IS NULL OR (urgent_call_fee > 0 AND priority = 'urgent')", name="urgent_call_fee"),
        CheckConstraint("length(btrim(comment)) BETWEEN 1 AND 2000", name="comment_length"),
        CheckConstraint("agreed_price IS NULL OR agreed_price >= 0", name="agreed_price_nonnegative"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("CASE WHEN jsonb_typeof(materials) = 'array' THEN jsonb_array_length(materials) <= 5 ELSE false END", name="materials_array"),
        CheckConstraint("(trashed_at IS NULL AND trashed_by_id IS NULL AND purge_after IS NULL) OR (trashed_at IS NOT NULL AND trashed_by_id IS NOT NULL AND (purge_after IS NULL OR purge_after > trashed_at))", name="trash_state"),
        Index("ix_requests_purge_after", "purge_after"),
        Index("ix_requests_status_created", "status_code", "created_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="RESTRICT"))
    dispatcher_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id", ondelete="RESTRICT"), index=True)
    status_code: Mapped[str] = mapped_column(ForeignKey("request_statuses.code", ondelete="RESTRICT"))
    priority: Mapped[str] = mapped_column(String(20))
    urgent_call_fee: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    comment: Mapped[str] = mapped_column(Text)
    materials: Mapped[list[dict]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    address: Mapped[str | None] = mapped_column(String(500))
    agreed_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    internal_comment: Mapped[str | None] = mapped_column(Text)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    client_name_snapshot: Mapped[str] = mapped_column(String(200))
    client_phone_snapshot: Mapped[str] = mapped_column(String(11))
    service_name_snapshot: Mapped[str] = mapped_column(String(200))
    catalog_price_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    catalog_price_unit_snapshot: Mapped[str | None] = mapped_column(String(100))
    idempotency_key: Mapped[UUID] = mapped_column(Uuid, unique=True)
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trashed_by_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id", ondelete="RESTRICT"))
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PurgedRequest(Base):
    """Minimal deletion receipt; no client names, comments or media references."""
    __tablename__ = 'purged_requests'
    request_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    key_digest: Mapped[str] = mapped_column(String(64), unique=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))
    purged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RequestStatusHistory(Base):
    __tablename__ = "request_status_history"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("requests.id", ondelete="RESTRICT"), index=True)
    old_status_code: Mapped[str | None] = mapped_column(ForeignKey("request_statuses.code", ondelete="RESTRICT"))
    new_status_code: Mapped[str] = mapped_column(ForeignKey("request_statuses.code", ondelete="RESTRICT"))
    changed_by_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id", ondelete="RESTRICT"))
    public_comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Appointment(TimestampMixin, Base):
    __tablename__ = "appointments"
    __table_args__ = (
        CheckConstraint("end_at > start_at", name="time_interval"),
        Index("ix_appointments_employee_time", "employee_id", "start_at", "end_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("requests.id", ondelete="RESTRICT"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="RESTRICT"))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_cancelled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint("state IN ('pending', 'processing', 'sent', 'failed')", name="state"),
        CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
        Index("ix_notifications_state_next_attempt", "state", "next_attempt_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("requests.id", ondelete="RESTRICT"), index=True)
    recipient_telegram_id: Mapped[int] = mapped_column(BigInteger)
    event_type: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    deduplication_key: Mapped[str] = mapped_column(String(200), unique=True)
    state: Mapped[str] = mapped_column(String(20), server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


__all__ = [
    "Appointment", "Employee", "Notification", "RequestStatus", "RequestStatusHistory",
    "Service", "ServiceCategory", "ServiceRequest", "StaffSession", "User", "PurgedRequest",
    "LegalCompany", "LegalDraft", "LegalVersion", "LegalEvent", "RequestArchiveEvent", "UrgentCallSettings", "BotUIDraft", "BotUIVersion",
]


class LegalCompany(Base):
    __tablename__ = 'legal_company'
    __table_args__ = (CheckConstraint('id = 1', name='singleton'), CheckConstraint('revision > 0', name='revision_positive'))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    fields: Mapped[dict] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(Integer)
    updated_by_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))


class LegalDraft(Base):
    __tablename__ = 'legal_drafts'
    __table_args__ = (CheckConstraint("kind IN ('terms', 'privacy', 'consent')", name='kind'),
                      CheckConstraint('revision > 0', name='revision_positive'))
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    template: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer)
    updated_by_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))


class LegalVersion(Base):
    __tablename__ = 'legal_versions'
    __table_args__ = (CheckConstraint("kind IN ('terms', 'privacy', 'consent')", name='kind'),
                      CheckConstraint('number > 0', name='number_positive'),
                      Index('uq_legal_versions_kind_number', 'kind', 'number', unique=True))
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    number: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    company_snapshot: Mapped[dict] = mapped_column(JSONB)
    template_snapshot: Mapped[str] = mapped_column(Text)
    published_by_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LegalEvent(Base):
    """Reserved for the subsequent consent flow; pre-registration identity is Telegram ID."""
    __tablename__ = 'legal_events'
    __table_args__ = (CheckConstraint('telegram_id > 0', name='telegram_id_positive'),
                      CheckConstraint("event_type IN ('accept', 'acknowledge', 'decline', 'withdraw')", name='event_type'),
                      Index('ix_legal_events_telegram_version', 'telegram_id', 'document_version_id', 'id'))
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger)
    document_version_id: Mapped[int] = mapped_column(ForeignKey('legal_versions.id', ondelete='RESTRICT'))
    event_type: Mapped[str] = mapped_column(String(20))
    method: Mapped[str] = mapped_column(String(30))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RequestArchiveEvent(Base):
    __tablename__ = 'request_archive_events'
    __table_args__ = (
        CheckConstraint("action IN ('archive', 'restore')", name='action'),
        Index('ix_request_archive_events_request_id_id', 'request_id', 'id'),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey('requests.id', ondelete='RESTRICT'))
    actor_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))
    action: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UrgentCallSettings(Base):
    """Singleton fee configuration; absent row or NULL fee disables the paid option."""
    __tablename__ = 'urgent_call_settings'
    __table_args__ = (CheckConstraint('id = 1', name='singleton'),
                      CheckConstraint('fee IS NULL OR fee > 0', name='fee_positive'),
                      CheckConstraint('revision > 0', name='revision_positive'))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    fee: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    revision: Mapped[int] = mapped_column(Integer)
    updated_by_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class BotUIDraft(Base):
    """Versioned draft, isolated from the active bot configuration."""
    __tablename__ = 'bot_ui_drafts'
    __table_args__ = (CheckConstraint('id = 1', name='singleton'),
                      CheckConstraint('revision > 0', name='revision_positive'),
                      CheckConstraint("jsonb_typeof(config) = 'object'", name='config_object'))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer)
    config: Mapped[dict] = mapped_column(JSONB)
    updated_by_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class BotUIVersion(Base):
    """Append-only snapshots. Highest committed ID is the selected version."""
    __tablename__ = 'bot_ui_versions'
    __table_args__ = (
        CheckConstraint("jsonb_typeof(config) = 'object'", name='config_object'),
        CheckConstraint("action IN ('publish', 'restore', 'default')", name='action'),
        CheckConstraint("(action = 'publish' AND draft_revision IS NOT NULL AND draft_revision >= 0 AND restored_from_id IS NULL) OR (action = 'restore' AND draft_revision IS NULL AND restored_from_id IS NOT NULL) OR (action = 'default' AND draft_revision IS NULL AND restored_from_id IS NULL)", name='source'),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    config: Mapped[dict] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(12))
    draft_revision: Mapped[int | None] = mapped_column(Integer)
    restored_from_id: Mapped[int | None] = mapped_column(ForeignKey('bot_ui_versions.id', ondelete='RESTRICT'))
    published_by_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='RESTRICT'))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
