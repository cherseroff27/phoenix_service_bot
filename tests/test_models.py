from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from app.config import get_settings
from app.database.base import Base
from app.database.models import (
    Appointment, Employee, Notification, RequestStatus, RequestStatusHistory,
    Service, ServiceCategory, ServiceRequest, User,
)
from app.database.session import create_engine, create_session_factory

TABLES = {
    "users", "employees", "service_categories", "services", "request_statuses",
    "requests", "request_status_history", "appointments", "notifications", "staff_sessions",
    "legal_company", "legal_drafts", "legal_versions", "legal_events", "request_archive_events", "urgent_call_settings", "bot_ui_drafts", "bot_ui_versions", "purged_requests",
}


def test_model_tables():
    assert set(Base.metadata.tables) == TABLES


def test_postgresql_ddl_compiles():
    for table in Base.metadata.sorted_tables:
        assert "CREATE TABLE" in str(CreateTable(table).compile(dialect=postgresql.dialect()))


@pytest.fixture
async def db():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text("SELECT current_database()"))
            assert actual == settings.test_postgres_db
            assert actual != settings.postgres_db
            assert actual.endswith("_test_db")
            try:
                yield session
            finally:
                await session.rollback()
    finally:
        await engine.dispose()


async def test_migrated_tables(db):
    connection = await db.connection()
    tables = await connection.run_sync(lambda conn: set(inspect(conn).get_table_names()))
    assert TABLES <= tables


async def create_example(db):
    suffix = uuid4().hex
    user = User(telegram_id=uuid4().int % (2**62) + 1, full_name="Тестовый Клиент", phone="79901234567")
    dispatcher = Employee(full_name="Тестовый Диспетчер", role="dispatcher", login=suffix, password_hash="test-only-not-a-real-hash")
    executor = Employee(full_name="Тестовый Исполнитель", role="executor")
    category = ServiceCategory(code=suffix, name="Тестовая категория")
    status = RequestStatus(code="test_" + suffix, name="Тестовый статус")
    db.add_all([user, dispatcher, executor, category, status])
    await db.flush()
    service = Service(category_id=category.id, code=suffix, name="Тестовая услуга")
    db.add(service)
    await db.flush()
    request = ServiceRequest(
        client_id=user.id, service_id=service.id, dispatcher_id=dispatcher.id,
        status_code=status.code, priority="normal", comment="Тестовая заявка",
        client_name_snapshot=user.full_name, client_phone_snapshot=user.phone,
        service_name_snapshot=service.name, idempotency_key=uuid4(),
    )
    db.add(request)
    await db.flush()
    return user, executor, request


async def test_request_history_schedule_notification(db):
    user, executor, request = await create_example(db)
    start = datetime.now(timezone.utc)
    history = RequestStatusHistory(request_id=request.id, new_status_code=request.status_code)
    appointment = Appointment(request_id=request.id, employee_id=executor.id, start_at=start, end_at=start + timedelta(hours=1))
    notification = Notification(request_id=request.id, recipient_telegram_id=user.telegram_id, event_type="test", deduplication_key=uuid4().hex)
    db.add_all([history, appointment, notification])
    await db.flush()
    assert await db.scalar(select(Appointment.id).where(Appointment.id == appointment.id)) == appointment.id
    assert notification.state == "pending"
    assert request.version == 1
    assert history.id is not None


async def test_invalid_phone_rejected(db):
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            db.add(User(telegram_id=uuid4().int % (2**62) + 1, full_name="Тестовый Клиент", phone="89901234567"))
            await db.flush()


async def test_duplicate_request_key_rejected(db):
    _, _, request = await create_example(db)
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            db.add(ServiceRequest(
                client_id=request.client_id, service_id=request.service_id,
                status_code=request.status_code, priority="normal", comment="Повтор",
                client_name_snapshot=request.client_name_snapshot,
                client_phone_snapshot=request.client_phone_snapshot,
                service_name_snapshot=request.service_name_snapshot,
                idempotency_key=request.idempotency_key,
            ))
            await db.flush()


async def test_invalid_appointment_interval_rejected(db):
    _, executor, request = await create_example(db)
    start = datetime.now(timezone.utc)
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            db.add(Appointment(request_id=request.id, employee_id=executor.id, start_at=start, end_at=start))
            await db.flush()
