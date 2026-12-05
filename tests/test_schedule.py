from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.database.models import Appointment, Employee
from app.services import dispatch_actions, schedule
from test_dispatch_web import csrf, sign_in, web  # noqa: F401
from test_requests import example, make_request  # noqa: F401


def test_schedule_interval():
    start, end = schedule.parse_interval('2026-12-07', '23:30', '2026-12-08', '01:00')
    assert start == datetime(2026, 12, 7, 20, 30, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 7, 22, tzinfo=timezone.utc)
    for args in [('2026-12-07', '12:00', '2026-12-07', '12:00'),
                 ('2026-12-07', '24:00', '2026-12-08', '01:00'),
                 ('2026-02-30', '12:00', '2026-12-08', '01:00')]:
        with pytest.raises(dispatch_actions.DispatchError):
            schedule.parse_interval(*args)
    assert schedule.parse_day('2026-12-07') == date(2026, 12, 7)
    with pytest.raises(dispatch_actions.DispatchError):
        schedule.parse_day('2026-02-30')


def test_schedule_permissions():
    r = SimpleNamespace(dispatcher_id=1)
    status = SimpleNamespace(is_terminal=False, is_initial=False)
    actor = SimpleNamespace(id=1, role='dispatcher', is_active=True)
    assert schedule.can_manage(r, actor, status)
    actor.id = 2
    assert not schedule.can_manage(r, actor, status)
    actor.role = 'admin'
    assert schedule.can_manage(r, actor, status)
    status.is_terminal = True
    assert not schedule.can_manage(r, actor, status)
    status.is_terminal = False
    actor.is_active = False
    assert not schedule.can_manage(r, actor, status)


def test_schedule_web_access_and_calendar(web, monkeypatch):
    client, _, _ = web
    assert client.get('/schedule').status_code == 303
    assert client.get('/requests/42/assignments').status_code == 303
    sign_in(client)
    monkeypatch.setattr(schedule, 'list_executors', AsyncMock(return_value=[]))
    listing = AsyncMock(return_value=([], []))
    monkeypatch.setattr(schedule, 'day_schedule', listing)
    response = client.get('/schedule?day=2026-12-07')
    assert response.status_code == 200 and '07.12.2026' in response.text
    assert 'Согласованы по времени, но без исполнителя' in response.text
    assert listing.call_args.args[1] == date(2026, 12, 7)
    assert client.get('/schedule?day=invalid').status_code == 400
    assert '/requests/42/assignments' in client.get('/requests/42').text


def test_schedule_web_action(web, monkeypatch):
    client, _, _ = web
    sign_in(client)
    token = csrf(client.get('/requests/42'))
    action = AsyncMock()
    monkeypatch.setattr(schedule, 'apply_assignment', action)
    fields = dict(version='1', action='add', employee_id='7', start_date='2026-12-07',
                  start_time='09:00', end_date='2026-12-07', end_time='10:00')
    assert client.post('/requests/42/assignments', data=dict(fields, csrf='bad')).status_code == 403
    action.assert_not_awaited()
    response = client.post('/requests/42/assignments', data=dict(fields, csrf=token))
    assert response.status_code == 303 and response.headers['location'].endswith('/assignments?saved=1')
    assert action.call_args.kwargs['actor_id'] == 1
    assert action.call_args.kwargs['employee_id'] == 7
    action.call_args.args[0].commit.assert_awaited_once()


async def test_schedule_database_assign_move_cancel(example):
    session, user, _, _, service, actor, executor = example
    other = Employee(full_name='Второй мастер', role='executor')
    session.add(other)
    await session.flush()
    r = await make_request(session, user, service)
    second = await make_request(session, user, service)
    for req in (r, second):
        await dispatch_actions.apply_action(session, request_id=req.id, actor_id=actor.id,
            expected_version=req.version, action='take')
    interval = dict(start_date='2090-12-07', start_time='09:00', end_date='2090-12-07', end_time='12:00')
    async def apply(req, action='add', **fields):
        await schedule.apply_assignment(session, request_id=req.id, actor_id=actor.id,
            expected_version=req.version, action=action, **fields)
    await apply(r, employee_id=executor.id, **interval)
    await apply(r, employee_id=other.id, **interval)
    appointments = await schedule.request_appointments(session, r.id)
    assert len(appointments) == 2
    first = next(a for a, _, _ in appointments if a.employee_id == executor.id)
    with pytest.raises(dispatch_actions.DispatchError, match='уже занят'):
        await apply(second, employee_id=executor.id, **interval)
    adjacent = dict(interval, start_time='12:00', end_time='13:00')
    await apply(second, employee_id=executor.id, **adjacent)
    with pytest.raises(dispatch_actions.DispatchError, match='уже занят'):
        await apply(r, 'move', appointment_id=first.id, **dict(interval, end_time='12:30'))
    await apply(r, 'move', appointment_id=first.id, **dict(interval, start_time='08:00'))
    assert first.start_at.hour == 5
    await apply(r, 'cancel', appointment_id=first.id)
    assert first.is_cancelled
    await apply(second, employee_id=executor.id, **interval)
    rows, _ = await schedule.day_schedule(session, date(2090, 12, 7), executor.id)
    assert sum(a.request_id == second.id for a, *_ in rows) == 2
    assert all(not a.is_cancelled for a, *_ in rows)


async def test_schedule_database_guards(example):
    session, user, _, _, service, actor, executor = example
    r = await make_request(session, user, service)
    interval = dict(start_date='2090-12-07', start_time='09:00', end_date='2090-12-07', end_time='12:00')
    async def assign(**kw):
        fields = dict(request_id=r.id, actor_id=actor.id, expected_version=r.version,
                      action='add', employee_id=executor.id, **interval)
        fields.update(kw)
        await schedule.apply_assignment(session, **fields)
    with pytest.raises(dispatch_actions.DispatchError):
        await assign()
    await dispatch_actions.apply_action(session, request_id=r.id, actor_id=actor.id,
        expected_version=r.version, action='take')
    with pytest.raises(dispatch_actions.DispatchError):
        await assign(actor_id=executor.id)
    with pytest.raises(dispatch_actions.DispatchError):
        await assign(employee_id=actor.id)
    with pytest.raises(dispatch_actions.DispatchError):
        await assign(expected_version=r.version-1)
    executor.is_active = False
    await session.flush()
    with pytest.raises(dispatch_actions.DispatchError):
        await assign()
    executor.is_active = True
    await session.flush()
    await assign()
    await dispatch_actions.apply_action(session, request_id=r.id, actor_id=actor.id,
        expected_version=r.version, action='transition', target_status='rejected', rejection_reason='Тест')
    a = await session.scalar(select(Appointment).where(Appointment.request_id == r.id))
    assert a.is_cancelled
    with pytest.raises(dispatch_actions.DispatchError):
        await assign()


def test_schedule_web_assignment_form(web, monkeypatch):
    from app.services import dispatch
    client, _, _ = web
    sign_in(client)
    original = dispatch.request_detail
    async def detail(session, request_id):
        row, history = await original(session, request_id)
        row[0].status_code = 'in_progress'
        row[0].dispatcher_id = 1
        row[0].scheduled_at = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
        return row, history
    monkeypatch.setattr(dispatch, 'request_detail', detail)
    monkeypatch.setattr(schedule, 'request_appointments', AsyncMock(return_value=[]))
    monkeypatch.setattr(schedule, 'list_executors', AsyncMock(return_value=[SimpleNamespace(id=7, full_name='Мастер', specialization='Клининг')]))
    response = client.get('/requests/42/assignments')
    assert response.status_code == 200 and 'Мастер' in response.text
    assert 'name="start_time" value="09:00"' in response.text
    assert 'name="end_time" value="10:00"' in response.text
    action = AsyncMock(side_effect=dispatch_actions.DispatchError('Исполнитель уже занят.', 409))
    monkeypatch.setattr(schedule, 'apply_assignment', action)
    response = client.post('/requests/42/assignments', data={'csrf': csrf(response), 'version': '1', 'action': 'add', 'employee_id': '7'})
    assert response.status_code == 409 and 'Исполнитель уже занят.' in response.text
    action.call_args.args[0].rollback.assert_awaited_once()


async def test_schedule_database_rescheduled_visit(example):
    session, user, _, _, service, actor, executor = example
    r = await make_request(session, user, service)
    await dispatch_actions.apply_action(session, request_id=r.id, actor_id=actor.id,
        expected_version=r.version, action='take')
    async def agree(value):
        await dispatch_actions.apply_action(session, request_id=r.id, actor_id=actor.id,
            expected_version=r.version, action='save', address='Тест', agreed_price='1000', scheduled_at=value)
    async def change(action, **kw):
        await schedule.apply_assignment(session, request_id=r.id, actor_id=actor.id,
            expected_version=r.version, action=action, **kw)
    await agree('2090-12-07T09:00')
    await change('add', employee_id=executor.id, start_date='2090-12-07', start_time='09:00',
        end_date='2090-12-07', end_time='10:00')
    rows, pending = await schedule.day_schedule(session, date(2090, 12, 7))
    assert any(a.request_id == r.id for a, *_ in rows)
    assert not any(req.id == r.id for req, _ in pending)
    await agree('2090-12-08T11:00')
    rows, pending = await schedule.day_schedule(session, date(2090, 12, 8))
    assert not any(a.request_id == r.id for a, *_ in rows)
    assert any(req.id == r.id for req, _ in pending)
    a = (await schedule.request_appointments(session, r.id))[0][0]
    await change('move', appointment_id=a.id, start_date='2090-12-08', start_time='11:00',
        end_date='2090-12-08', end_time='12:00')
    rows, pending = await schedule.day_schedule(session, date(2090, 12, 8))
    assert any(a.request_id == r.id for a, *_ in rows)
    assert not any(req.id == r.id for req, _ in pending)
