from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.database.models import Employee, Notification
from app.services import dispatch_actions, employees, notification_links as links, notifications as notices
from test_dispatch_web import csrf, sign_in, web  # noqa: F401
from test_requests import example, make_request  # noqa: F401


SECRET = 'test-secret-' * 5
NOW = datetime(2026, 12, 5, 6, tzinfo=timezone.utc)


def test_notification_link_code():
    code = links.make_link_code(SECRET, 123, 456)
    assert links.read_link_code(SECRET, code, 456) == 123
    for secret, data, bot in [(SECRET, code+'x', 456), (SECRET, code, 789), ('another-secret-'*4, code, 456)]:
        with pytest.raises(employees.EmployeeError):
            links.read_link_code(secret, data, bot)
    with pytest.raises(ValueError):
        links.make_link_code('short', 123, 456)


def test_notification_reminder_intervals():
    assert notices.reminder_slot(NOW, NOW+timedelta(minutes=4), 5, 30) is None
    assert notices.reminder_slot(NOW, NOW+timedelta(minutes=5), 5, 30) == 0
    assert notices.reminder_slot(NOW, NOW+timedelta(minutes=34), 5, 30) == 0
    assert notices.reminder_slot(NOW, NOW+timedelta(minutes=35), 5, 30) == 1
    assert notices.reminder_slot(NOW, NOW+timedelta(minutes=14), 15, 30) is None
    assert notices.reminder_slot(NOW, NOW+timedelta(minutes=95), 5, 30) == 3
    assert notices.retry_delay(1) == 5
    assert notices.retry_delay(4, 90) == 90
    assert notices.retry_delay(100) == 3600


def test_notification_messages():
    r = SimpleNamespace(id=1, service_name_snapshot='Услуга', priority='urgent',
        client_name_snapshot='Тестовый клиент', client_phone_snapshot='79900000000',
        created_at=NOW, comment='<b>Комментарий</b>', internal_comment='SECRET',
        scheduled_at=NOW, agreed_price=None, rejection_reason='Причина', status_code='rejected')
    staff = notices.staff_message(r)
    assert 'ФН-000001' in staff and '79900000000' in staff and 'Срочно' in staff
    assert '09:00' in staff and '<b>Комментарий</b>' in staff and 'SECRET' not in staff
    client = notices.client_message(r, 'Отказ', 'request.status_changed')
    assert 'Причина' in client and '09:00' in client
    assert 'SECRET' not in client and '79900000000' not in client and '<b>' not in client
    assert 'Изменено время' in notices.client_message(r, 'В работе', 'request.time_changed')


@pytest.mark.asyncio
async def test_notification_delivery_states(monkeypatch):
    n = SimpleNamespace(id=1, request_id=1, recipient_telegram_id=2, attempts=0, state='pending',
        locked_at=None, sent_at=None, last_error=None, next_attempt_at=NOW)
    session = SimpleNamespace(scalar=AsyncMock(return_value=n))
    config = notices.NotificationSettings(_env_file=None, max_attempts=2)
    message_for = AsyncMock(return_value='message')
    monkeypatch.setattr(notices, 'message_for', message_for)
    in_transaction = False

    @asynccontextmanager
    async def begin():
        nonlocal in_transaction
        assert not in_transaction
        in_transaction = True
        try:
            yield session
        finally:
            in_transaction = False

    sessions = SimpleNamespace(begin=begin)
    failure = notices.DeliveryError('temporary')
    async def send(chat, message):
        assert not in_transaction
        assert n.state == 'processing' and n.locked_at is not None
        if failure is not None:
            raise failure

    assert await notices.process_one(sessions, config, send, NOW)
    assert n.state == 'pending' and n.attempts == 1 and n.last_error == 'temporary'
    assert await notices.process_one(sessions, config, send, NOW)
    assert n.state == 'pending' and n.attempts == 2
    assert n.next_attempt_at >= datetime.now(timezone.utc) + timedelta(minutes=14)
    failure = None
    assert await notices.process_one(sessions, config, send, NOW)
    assert n.state == 'sent' and n.attempts == 3 and n.sent_at is not None
    n.attempts = 0
    failure = notices.DeliveryError('forbidden', permanent=True)
    await notices.process_one(sessions, config, send, NOW)
    assert n.state == 'failed' and n.attempts == 1
    message_for.return_value = None
    never = AsyncMock()
    await notices.process_one(sessions, config, never, NOW)
    assert n.state == 'failed' and n.last_error == 'obsolete_or_recipient_unavailable'
    never.assert_not_awaited()
    # A recipient/status change after reservation is checked before sending.
    n.state = 'pending'
    message_for.side_effect = ['message', None]
    await notices.process_one(sessions, config, never, NOW)
    assert n.state == 'failed' and n.last_error == 'obsolete_or_recipient_unavailable'
    never.assert_not_awaited()


def test_notification_link_web(web, monkeypatch):
    client, actor, _ = web
    member = SimpleNamespace(id=12, full_name='Диспетчер', role='dispatcher', phone=None,
        specialization=None, login='staff', is_active=True, telegram_id=None, updated_at=NOW)
    monkeypatch.setattr(employees, 'get_employee', AsyncMock(return_value=member))
    change = AsyncMock()
    monkeypatch.setattr(links, 'set_staff_chat', change)
    from app.web import main
    monkeypatch.setattr(main, 'get_settings', lambda: SimpleNamespace(bot_token=SimpleNamespace(get_secret_value=lambda:'456:dummy')))
    sign_in(client)
    form = {'csrf':csrf(client.get('/requests')), 'operation':'link',
            'expected_updated_at':NOW.isoformat(), 'code':links.make_link_code(SECRET,123,456)}
    assert client.post('/employees/12/telegram', data=form).status_code == 403
    actor.role = 'admin'
    assert 'Код привязки' in client.get('/employees/12').text
    assert client.post('/employees/12/telegram', data={**form,'csrf':'bad'}).status_code == 403
    change.assert_not_awaited()
    assert client.post('/employees/12/telegram', data=form).status_code == 303
    assert change.call_args.kwargs['telegram_id'] == 123
    assert client.post('/employees/12/telegram', data={**form,'operation':'unlink'}).status_code == 303
    assert change.call_args.kwargs['telegram_id'] is None


async def test_notification_database_reminders(example):
    session, user, _, _, service, actor, executor = example
    r = await make_request(session,user,service)
    config = notices.NotificationSettings(_env_file=None)
    now = r.created_at + timedelta(minutes=6)
    await notices.enqueue_reminders(session,config,now)
    await notices.enqueue_reminders(session,config,now)
    rows = (await session.scalars(select(Notification).where(Notification.request_id==r.id,
        Notification.event_type=='request.reminder'))).all()
    own = [n for n in rows if n.recipient_telegram_id==actor.telegram_id]
    assert len(own)==1 and all(n.recipient_telegram_id != executor.telegram_id for n in rows)
    assert 'ожидает обработки' in await notices.message_for(session,own[0],config,now)
    await dispatch_actions.apply_action(session,request_id=r.id,actor_id=actor.id,
        expected_version=r.version,action='take')
    assert await notices.message_for(session,own[0],config,now) is None


async def test_notification_database_time_and_link(example):
    session, user, _, _, service, actor, _ = example
    admin = Employee(role='admin', full_name='Тестовый админ', login=uuid4().hex, password_hash='test-only')
    session.add(admin)
    await session.flush()
    new_id=uuid4().int % (2**62)+1
    await links.set_staff_chat(session,actor_id=admin.id,employee_id=actor.id,
        expected_updated_at=actor.updated_at.isoformat(),telegram_id=new_id)
    assert actor.telegram_id==new_id
    r=await make_request(session,user,service)
    await dispatch_actions.apply_action(session,request_id=r.id,actor_id=actor.id,expected_version=r.version,action='take')
    for value in ('2026-12-07T14:30','2026-12-07T14:30',''):
        await dispatch_actions.apply_action(session,request_id=r.id,actor_id=actor.id,expected_version=r.version,
            action='save',address='Тест',agreed_price='1000',scheduled_at=value)
    rows=(await session.scalars(select(Notification).where(Notification.request_id==r.id,
        Notification.event_type=='request.time_changed').order_by(Notification.id))).all()
    assert len(rows)==2 and rows[-1].payload['scheduled_at'] is None
    config=notices.NotificationSettings(_env_file=None)
    assert await notices.message_for(session, rows[0], config, NOW) is None
    assert 'уточняется' in await notices.message_for(session, rows[-1], config, NOW)


async def test_notification_database_delivery(example):
    session, user, _, _, service, actor, _ = example
    r = await make_request(session, user, service)
    config = notices.NotificationSettings(_env_file=None)
    now = datetime.now(timezone.utc)
    event = await session.scalar(select(Notification).where(Notification.request_id == r.id,
        Notification.event_type == 'request.created', Notification.recipient_telegram_id == actor.telegram_id))
    assert event is not None
    # Isolate this one event within the rollback-only test transaction.
    await session.execute(update(Notification).where(Notification.id != event.id).values(state='failed'))
    event.next_attempt_at = now
    await session.flush()
    claim = await notices.reserve_one(session, config, now)
    assert claim.id == event.id and claim.recipient == actor.telegram_id
    assert event.state == 'processing' and event.attempts == 1
    await session.flush()
    assert await notices.reserve_one(session, config, now) is None
    # Expired reservations are recoverable and a stale claim cannot finish them.
    later = now + timedelta(minutes=3)
    newer = await notices.reserve_one(session, config, later)
    await session.flush()
    assert newer.id == claim.id and newer.attempts == 2
    assert not await notices.finish_delivery(session, claim, config, None, later)
    assert await notices.finish_delivery(session, newer, config, None, later)
    await session.flush()
    await session.refresh(event)
    assert event.state == 'sent' and event.attempts == 2 and event.sent_at is not None
    assert await notices.reserve_one(session, config, later) is None


async def test_notification_database_recovery(example):
    session, user, _, _, service, actor, _ = example
    actor.telegram_id = None
    await session.flush()
    r = await make_request(session, user, service)
    actor.telegram_id = uuid4().int % (2**62) + 1
    await session.flush()
    now = datetime.now(timezone.utc)
    await notices.recover_notifications(session, now)
    await notices.recover_notifications(session, now)
    event = await session.scalar(select(Notification).where(Notification.request_id == r.id,
        Notification.event_type == 'request.created', Notification.recipient_telegram_id == actor.telegram_id))
    assert event is not None
    event.state, event.last_error, event.attempts = 'failed', 'telegram_temporary_error', 8
    await session.flush()
    await notices.recover_notifications(session, now)
    await session.refresh(event)
    assert event.state == 'pending' and event.attempts == 8
    event.state, event.last_error = 'failed', 'telegram_recipient_or_message_unavailable'
    await session.flush()
    await notices.recover_notifications(session, now)
    await session.refresh(event)
    assert event.state == 'failed'
    await dispatch_actions.apply_action(session, request_id=r.id, actor_id=actor.id,
        expected_version=r.version, action='take')
    actor.telegram_id = uuid4().int % (2**62) + 1
    await session.flush()
    await notices.recover_notifications(session, now)
    assert await session.scalar(select(Notification.id).where(Notification.request_id == r.id,
        Notification.event_type == 'request.created', Notification.recipient_telegram_id == actor.telegram_id)) is None
