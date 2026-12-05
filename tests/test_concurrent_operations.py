"""Real concurrent transactions, limited strictly to the configured test DB."""
import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text

from app.config import get_settings
from app.database.models import (Appointment, Employee, Notification, RequestStatusHistory,
    Service, ServiceCategory, ServiceRequest, User)
from app.database.session import create_engine, create_session_factory
from app.services import dispatch_actions, notifications, schedule
from test_requests import make_request


@pytest.fixture
async def concurrent_data():
    settings = get_settings()
    engine = create_engine(testing=True)
    sessions = create_session_factory(engine)
    try:
        async with sessions.begin() as s:
            actual = await s.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db
            assert actual.endswith('_test_db')
            code = uuid4().hex
            user = User(telegram_id=uuid4().int % (2**62)+1, full_name='Тест Конкурентный', phone='79900000000')
            cat = ServiceCategory(code=code, name='Тест конкурентности')
            actors = [Employee(full_name='Тестовый диспетчер', role='dispatcher',
                login=uuid4().hex, password_hash='test-only') for _ in range(2)]
            executor = Employee(full_name='Тестовый исполнитель', role='executor')
            s.add_all([user, cat, executor, *actors])
            await s.flush()
            service = Service(category_id=cat.id, code=code, name='Тестовая услуга')
            s.add(service)
            await s.flush()
        try:
            yield sessions, user, service, actors, executor
        finally:
            # Delete only rows owned by this fixture, including notifications for
            # any other recipients. No truncation or changes to existing test data.
            async with sessions.begin() as s:
                own = select(ServiceRequest.id).where(ServiceRequest.client_id == user.id)
                for model in (Notification, RequestStatusHistory, Appointment):
                    await s.execute(delete(model).where(model.request_id.in_(own)))
                await s.execute(delete(ServiceRequest).where(ServiceRequest.client_id == user.id))
                await s.execute(delete(Service).where(Service.id == service.id))
                await s.execute(delete(ServiceCategory).where(ServiceCategory.id == cat.id))
                await s.execute(delete(User).where(User.id == user.id))
                await s.execute(delete(Employee).where(Employee.id.in_([a.id for a in actors]+[executor.id])))
    finally:
        await engine.dispose()


async def race(sessions, operations):
    barrier = asyncio.Barrier(len(operations))
    async def run(operation):
        try:
            async with sessions.begin() as s:
                await s.execute(text("SET LOCAL statement_timeout = '10s'"))
                # Force distinct connections before starting the operations.
                await s.scalar(text('SELECT pg_backend_pid()'))
                await barrier.wait()
                return await operation(s)
        except dispatch_actions.DispatchError as exc:
            return exc.status_code
    async with asyncio.timeout(25):
        results = await asyncio.gather(*(run(op) for op in operations), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results


async def test_concurrent_request_creation_and_take(concurrent_data):
    sessions, user, service, actors, _ = concurrent_data
    key = uuid4()
    async def create(s):
        return (await make_request(s, user, service, key)).id
    ids = await race(sessions, [create, create])
    assert ids[0] == ids[1]
    rid = ids[0]
    def take(actor):
        async def run(s):
            await dispatch_actions.apply_action(s, request_id=rid, actor_id=actor.id,
                expected_version=1, action='take')
            return 'ok'
        return run
    results = await race(sessions, [take(a) for a in actors])
    assert results.count('ok') == 1 and results.count(409) == 1
    async with sessions() as s:
        r = await s.get(ServiceRequest, rid)
        assert r.dispatcher_id == actors[results.index('ok')].id
        assert r.version == 2 and r.status_code == 'in_progress'
        assert await s.scalar(select(func.count()).select_from(ServiceRequest).where(ServiceRequest.idempotency_key == key)) == 1
        assert await s.scalar(select(func.count()).select_from(RequestStatusHistory).where(RequestStatusHistory.request_id == rid)) == 2


async def test_concurrent_executor_booking(concurrent_data):
    sessions, user, service, actors, executor = concurrent_data
    async with sessions.begin() as s:
        rows = [await make_request(s, user, service) for _ in actors]
        for r, actor in zip(rows, actors):
            await dispatch_actions.apply_action(s, request_id=r.id, actor_id=actor.id,
                expected_version=r.version, action='take')
    def book(r, actor):
        async def run(s):
            await schedule.apply_assignment(s, request_id=r.id, actor_id=actor.id,
                expected_version=r.version, action='add', employee_id=executor.id,
                start_date='2090-12-07', start_time='09:00', end_date='2090-12-07', end_time='10:00')
            return 'ok'
        return run
    results = await race(sessions, [book(r, actor) for r, actor in zip(rows, actors)])
    assert results.count('ok') == 1 and results.count(409) == 1
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(Appointment).where(Appointment.employee_id == executor.id)) == 1


async def test_concurrent_notification_delivery(concurrent_data):
    sessions, user, service, actors, _ = concurrent_data
    async with sessions.begin() as s:
        r = await make_request(s, user, service)
        await dispatch_actions.apply_action(s, request_id=r.id, actor_id=actors[0].id,
            expected_version=r.version, action='take')
        event = await s.scalar(select(Notification).where(Notification.request_id == r.id,
            Notification.event_type == 'request.status_changed', Notification.recipient_telegram_id == user.telegram_id))
        event.next_attempt_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
    config = notifications.NotificationSettings(_env_file=None)
    started, release = asyncio.Event(), asyncio.Event()
    sent = []
    async def send(recipient, message):
        assert recipient == user.telegram_id
        sent.append(recipient)
        started.set()
        await release.wait()
    # Temporarily lock unrelated queue rows in the test DB; never modify them.
    async with sessions.begin() as guard:
        await guard.execute(select(Notification.id).where(Notification.id != event.id).with_for_update())
        task = asyncio.create_task(notifications.process_one(sessions, config, send))
        try:
            async with asyncio.timeout(10):
                await started.wait()
                async with sessions.begin() as s:
                    # No queue or recipient lock may survive into the send callback.
                    row = await s.scalar(select(Notification).where(Notification.id == event.id).with_for_update(nowait=True))
                    assert row.state == 'processing' and row.attempts == 1
                    assert await s.scalar(select(User.id).where(User.id == user.id).with_for_update(nowait=True)) == user.id
                assert not await notifications.process_one(sessions, config, send)
        finally:
            release.set()
            async with asyncio.timeout(10):
                assert await task
    async with sessions() as s:
        row = await s.get(Notification, event.id)
        assert row.state == 'sent' and row.attempts == 1
        assert sent == [user.telegram_id]
