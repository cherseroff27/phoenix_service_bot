from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.database.models import Notification, ServiceRequest
from app.services import dispatch_actions as actions, employees, requests
from app.services.passwords import hash_password, verify_password
from test_requests import example, make_request  # noqa: F401
from test_dispatch_web import csrf, sign_in, web  # noqa: F401
from test_employees import fields


def test_six_character_password():
    encoded = hash_password('abc123')
    assert encoded.startswith('$argon2id$') and verify_password('abc123', encoded)
    assert verify_password('previous-long-password', hash_password('previous-long-password'))
    for invalid in ('12345', 'x' * 129):
        with pytest.raises(ValueError):
            hash_password(invalid)
    assert employees.clean_fields(role='dispatcher', creating=True,
        **fields(password='abc123', repeat_password='abc123'))['login'] == 'staff-test'
    with pytest.raises(employees.EmployeeError):
        employees.clean_fields(role='dispatcher', creating=True,
            **fields(password='abc12', repeat_password='abc12'))


def test_scheduled_time_validation():
    expected = datetime(2026, 12, 7, 11, 30, tzinfo=timezone.utc)
    assert actions.parse_scheduled_at('2026-12-07T14:30') == expected
    assert requests.local_datetime_input(expected) == '2026-12-07T14:30'
    assert actions.parse_scheduled_at('') is None
    assert requests.local_datetime_input(None) == ''
    for invalid in ('2026-02-30T14:30', '2026-12-07T25:30', '2026-12-07', '2026-12-07T14:30+03:00'):
        with pytest.raises(actions.DispatchError):
            actions.parse_scheduled_at(invalid)


def test_scheduled_time_client_card():
    r = ServiceRequest(id=1, service_name_snapshot='Услуга', priority='normal', comment='Тест',
        created_at=datetime(2026,12,5,tzinfo=timezone.utc),
        scheduled_at=datetime(2026,12,7,11,30,tzinfo=timezone.utc), agreed_price=Decimal('5000'))
    assert 'Согласованное время: 07.12.2026 14:30 (UTC+3)' in requests.request_text(r, 'Согласована')
    r.scheduled_at = None
    assert 'Время оказания услуги: уточняется.' in requests.request_text(r, 'Новая')


def test_web_scheduled_time_form(web, monkeypatch):
    client, actor, _ = web
    actor.password_hash = hash_password('abc123')
    assert sign_in(client, 'abc123').status_code == 303
    action = AsyncMock()
    monkeypatch.setattr(actions, 'apply_action', action)
    monkeypatch.setattr(actions, 'allowed_actions', lambda *args: (False, True, []))
    page = client.get('/requests/42')
    assert 'Согласованное время' in page.text
    assert 'type="date" name="scheduled_date"' in page.text
    assert 'type="text" name="scheduled_time"' in page.text
    assert 'type="datetime-local"' not in page.text
    form = {'action':'save', 'version':'1', 'csrf':csrf(page), 'scheduled_at':'2026-12-07T14:30'}
    assert client.post('/requests/42/action', data=form).status_code == 303
    assert action.call_args.kwargs['scheduled_at'] == '2026-12-07T14:30'
    form['scheduled_at'] = ''
    assert client.post('/requests/42/action', data=form).status_code == 303
    assert action.call_args.kwargs['scheduled_at'] == ''


def test_web_24_hour_time_submission(web, monkeypatch):
    client, _, _ = web
    assert sign_in(client).status_code == 303
    action = AsyncMock()
    monkeypatch.setattr(actions, 'apply_action', action)
    monkeypatch.setattr(actions, 'allowed_actions', lambda *args: (False, True, []))
    from app.services import dispatch
    original_detail = dispatch.request_detail

    async def detail_with_time(session, request_id):
        row, history = await original_detail(session, request_id)
        row[0].scheduled_at = datetime(2026, 12, 7, 15, 30, tzinfo=timezone.utc)
        return row, history

    monkeypatch.setattr(dispatch, 'request_detail', detail_with_time)
    page = client.get('/requests/42')
    assert 'name="scheduled_date" value="2026-12-07"' in page.text
    assert 'name="scheduled_time" value="18:30"' in page.text
    base = {'action': 'save', 'version': '1', 'csrf': csrf(page)}
    for date, time, expected in (
        ('2026-12-07', '00:00', '2026-12-07T00:00'),
        ('2026-12-07', '18:30', '2026-12-07T18:30'),
        ('2026-12-07', '23:59', '2026-12-07T23:59'),
        ('', '', ''),
    ):
        response = client.post('/requests/42/action', data={**base, 'scheduled_date': date, 'scheduled_time': time})
        assert response.status_code == 303
        assert action.call_args.kwargs['scheduled_at'] == expected
    for date, time in (('2026-12-07', '24:00'), ('2026-12-07', '12:10 PM'),
                       ('2026-12-07', ''), ('', '14:30'), ('2026-02-30', '14:30')):
        action.reset_mock()
        response = client.post('/requests/42/action', data={**base, 'scheduled_date': date, 'scheduled_time': time})
        assert response.status_code == 400
        action.assert_not_awaited()
    # The same fields are submitted when changing the status.
    response = client.post('/requests/42/action', data={**base, 'action': 'transition',
        'target_status': 'agreed', 'scheduled_date': '2026-12-07', 'scheduled_time': '15:20'})
    assert response.status_code == 303
    assert action.call_args.kwargs['scheduled_at'] == '2026-12-07T15:20'


async def test_scheduled_time_database(example):
    session, user, _, _, service, actor, _ = example
    r = await make_request(session, user, service)
    assert r.scheduled_at is None
    async def perform(action, **kw):
        await actions.apply_action(session, request_id=r.id, actor_id=actor.id,
            expected_version=r.version, action=action, **kw)
    await perform('take')
    await perform('save', address='Тест', agreed_price='5000', scheduled_at='2026-12-07T14:30')
    expected = datetime(2026,12,7,11,30,tzinfo=timezone.utc)
    await session.refresh(r)
    assert r.scheduled_at == expected
    v = r.version
    await perform('save', address='Тест', agreed_price='5000', scheduled_at='2026-12-07T14:30')
    assert r.version == v
    with pytest.raises(actions.DispatchError):
        await perform('save', address='Тест', agreed_price='5000', scheduled_at='invalid')
    assert r.version == v and r.scheduled_at == expected
    await perform('transition', target_status='agreed', address='Тест', agreed_price='5000')
    assert r.scheduled_at == expected
    notice = await session.scalar(select(Notification).where(Notification.request_id==r.id,
        Notification.event_type=='request.status_changed').order_by(Notification.id.desc()).limit(1))
    assert notice.payload['scheduled_at'] == expected.isoformat()
    await perform('save', address='Тест', agreed_price='5000', scheduled_at='')
    await session.refresh(r)
    assert r.scheduled_at is None
