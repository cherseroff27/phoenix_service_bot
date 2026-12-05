from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.database.models import Employee, Notification, RequestStatusHistory
from app.services import dispatch_actions as actions
from test_requests import example, make_request  # reuse rollback-only test database fixture


def test_dispatch_price_and_text_validation():
    assert actions.parse_price(' 1250,50 ') == Decimal('1250.50')
    assert actions.parse_price('0') == Decimal('0')
    assert actions.parse_price('') is None
    for bad in ('-1', 'NaN', 'Infinity', '1e3', '10000000000', '1.001', '1 250'):
        with pytest.raises(actions.DispatchError):
            actions.parse_price(bad)
    assert actions.clean_text('  адрес  ', 500, 'Адрес') == 'адрес'
    with pytest.raises(actions.DispatchError):
        actions.clean_text('x'*501, 500, 'Адрес')


def test_dispatch_action_visibility():
    statuses = [SimpleNamespace(code='new', is_initial=True, is_terminal=False, allowed_transitions=['in_progress']),
                SimpleNamespace(code='in_progress', is_initial=False, is_terminal=False, allowed_transitions=['agreed']),
                SimpleNamespace(code='agreed', is_initial=False, is_terminal=False, allowed_transitions=[])]
    r = SimpleNamespace(status_code='new', dispatcher_id=None)
    staff = SimpleNamespace(id=1, role='dispatcher')
    assert actions.allowed_actions((r,), staff, statuses)[:2] == (True, False)
    r.status_code, r.dispatcher_id = 'in_progress', 2
    assert actions.allowed_actions((r,), staff, statuses) == (False, False, [])
    staff.role = 'admin'
    assert actions.allowed_actions((r,), staff, statuses) == (False, True, [statuses[2]])


async def test_dispatch_lifecycle_and_events(example):
    session, user, _, _, service, employee, _ = example
    r = await make_request(session, user, service)
    async def perform(action, **kw):
        await actions.apply_action(session, request_id=r.id, actor_id=employee.id,
                                   expected_version=r.version, action=action, **kw)
    await perform('take')
    assert r.status_code == 'in_progress' and r.dispatcher_id == employee.id and r.accepted_at is not None
    await perform('save', address='Тестовый адрес', agreed_price='1500,50', internal_comment='INTERNAL')
    assert r.status_code == 'in_progress' and r.agreed_price == Decimal('1500.50')
    for target in ('agreed', 'performing', 'completed'):
        await perform('transition', target_status=target, address='Тестовый адрес',
                      agreed_price='1500,50', internal_comment='INTERNAL')
    history = (await session.scalars(select(RequestStatusHistory).where(RequestStatusHistory.request_id == r.id).order_by(RequestStatusHistory.id))).all()
    assert [h.new_status_code for h in history] == ['new', 'in_progress', 'agreed', 'performing', 'completed']
    assert all(h.changed_by_id == employee.id for h in history[1:])
    events = (await session.scalars(select(Notification).where(Notification.request_id == r.id,
         Notification.event_type == 'request.status_changed').order_by(Notification.id))).all()
    assert [e.payload['status_code'] for e in events] == ['in_progress', 'agreed', 'performing', 'completed']
    assert all(e.recipient_telegram_id == user.telegram_id and e.state == 'pending' and 'INTERNAL' not in str(e.payload) for e in events)
    with pytest.raises(actions.DispatchError):
        await perform('save')


async def test_dispatch_guards_and_rejection(example):
    session, user, _, _, service, employee, executor = example
    r = await make_request(session, user, service)
    other = Employee(full_name='Другой диспетчер', role='dispatcher', login=uuid4().hex, password_hash='test-only')
    session.add(other)
    await session.flush()
    async def perform(action, actor=None, version=None, **kw):
        await actions.apply_action(session, request_id=r.id, actor_id=actor or employee.id,
                                   expected_version=r.version if version is None else version, action=action, **kw)
    initial = r.version
    with pytest.raises(actions.DispatchError) as err:
        await perform('take', actor=executor.id)
    assert err.value.status_code == 403
    await perform('take')
    with pytest.raises(actions.DispatchError) as err:
        await perform('take', actor=other.id, version=initial)
    assert err.value.status_code == 409
    with pytest.raises(actions.DispatchError) as err:
        await perform('save', actor=other.id)
    assert err.value.status_code == 403
    for target in ('completed', 'agreed', 'rejected'):
        with pytest.raises(actions.DispatchError):
            await perform('transition', target_status=target)
    assert r.status_code == 'in_progress' and r.version == initial+1
    await perform('transition', target_status='rejected', rejection_reason='Не согласовали сроки', internal_comment='INTERNAL')
    assert r.status_code == 'rejected' and r.rejection_reason == 'Не согласовали сроки'
    event = await session.scalar(select(Notification).where(Notification.request_id == r.id,
        Notification.event_type == 'request.status_changed').order_by(Notification.id.desc()).limit(1))
    assert event.payload['public_comment'] == 'Не согласовали сроки' and 'INTERNAL' not in str(event.payload)
