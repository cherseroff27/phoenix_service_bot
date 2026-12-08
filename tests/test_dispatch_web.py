import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import get_settings
from app.database.models import Employee, Service, ServiceCategory, User
from app.database.session import create_engine, create_session_factory
from app.services import dispatch, dispatch_actions, requests, web_auth
from app.services.passwords import hash_password
from app.web.main import create_app


@pytest.fixture
def web(monkeypatch):
    employee = SimpleNamespace(id=1, full_name='Диспетчер', role='dispatcher', is_active=True,
                               password_hash=hash_password('test-password-123'))
    r = SimpleNamespace(id=42, status_code='new', service_name_snapshot='Сантехника',
                        client_name_snapshot='Тестовый клиент', client_phone_snapshot='79900000000',
                        priority='urgent', created_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
                        address=None, catalog_price_snapshot=Decimal('1250'), catalog_price_unit_snapshot='час',
                        agreed_price=None, comment='<script>alert(1)</script>', internal_comment=None,
                        rejection_reason=None, version=1, dispatcher_id=None, scheduled_at=None)
    row = (r, 'Новая', None)
    seen = {}

    @asynccontextmanager
    async def factory():
        yield SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    async def by_login(session, login):
        return employee if login == 'admin' and employee.is_active and employee.role in dispatch.WEB_ROLES else None

    async def active(session, employee_id):
        return employee if employee_id == 1 and employee.is_active and employee.role in dispatch.WEB_ROLES else None

    async def statuses(session):
        return [SimpleNamespace(code='new', name='Новая', is_initial=True, is_terminal=False, allowed_transitions=['in_progress']),
                SimpleNamespace(code='in_progress', name='В работе', is_initial=False, is_terminal=False, allowed_transitions=['agreed', 'rejected'])]

    async def listing(session, **kwargs):
        seen.update(kwargs)
        return [row], 1, 1, 1

    async def counts(session, **kwargs):
        return {'new': 1, 'in_progress': 0}

    async def detail(session, request_id):
        return (row, [(SimpleNamespace(created_at=r.created_at, public_comment=None), 'Новая', None)]) if request_id == 42 else (None, [])

    # Explicit in-memory stand-in for the server session repository in HTTP tests.
    # Its real SQL implementation is exercised by test_web_auth_database.
    stored = {}

    async def create_staff_session(session, employee_id, fingerprint):
        import secrets
        token = secrets.token_urlsafe(32)
        stored[token] = SimpleNamespace(employee_id=employee_id, fingerprint=fingerprint)
        return token

    async def find_staff_session(session, token):
        return stored.get(token)

    async def revoke_staff_session(session, token):
        stored.pop(token, None)

    monkeypatch.setattr(web_auth, 'create_session', create_staff_session)
    monkeypatch.setattr(web_auth, 'find_session', find_staff_session)
    monkeypatch.setattr(web_auth, 'revoke_session', revoke_staff_session)
    monkeypatch.setattr(dispatch, 'employee_by_login', by_login)
    monkeypatch.setattr(dispatch, 'active_employee', active)
    monkeypatch.setattr(dispatch, 'list_statuses', statuses)
    monkeypatch.setattr(dispatch, 'list_dispatch_requests', listing)
    monkeypatch.setattr(dispatch, 'status_counts', counts)
    monkeypatch.setattr(dispatch, 'request_detail', detail)
    with TestClient(create_app('test-secret-' * 5, session_factory=factory), follow_redirects=False) as client:
        yield client, employee, seen


def csrf(response):
    return re.search(r'name="csrf" value="([^"]+)"', response.text).group(1)


def sign_in(client, password='test-password-123'):
    token = csrf(client.get('/login'))
    return client.post('/login', data={'login': 'admin', 'password': password, 'csrf': token})


def test_web_unauthenticated(web):
    client, _, _ = web
    for path in ['/requests', '/requests/42']:
        response = client.get(path)
        assert response.status_code == 303 and response.headers['location'] == '/login'
        assert 'Тестовый клиент' not in response.text


def test_web_login_and_csrf(web):
    client, _, _ = web
    assert client.post('/login', data={'login': 'admin', 'password': 'test-password-123', 'csrf': 'bad'}).status_code == 403
    assert sign_in(client, 'wrong').status_code == 401
    response = sign_in(client)
    assert response.status_code == 303
    assert 'httponly' in response.headers['set-cookie'].lower()
    assert client.get('/requests').status_code == 200


def test_web_listing_and_detail(web):
    client, _, seen = web
    sign_in(client)
    response = client.get('/requests', params={'status': 'new', 'priority': 'urgent', 'q': 'ФН-000042'})
    assert response.status_code == 200 and 'ФН-000042' in response.text
    assert seen == {'status': 'new', 'priority': 'urgent', 'search': 'ФН-000042', 'page': 1, 'archived': False}
    assert response.headers['cache-control'] == 'no-store'
    response = client.get('/requests/42')
    assert response.status_code == 200 and 'История статусов' in response.text
    assert '&lt;script&gt;' in response.text and '<script>alert(1)</script>' not in response.text
    assert client.get('/requests/999').status_code == 404


def test_web_revocation_and_logout(web):
    client, employee, _ = web
    sign_in(client)
    token = csrf(client.get('/requests'))
    assert client.post('/logout', data={'csrf': 'bad'}).status_code == 403
    assert client.post('/logout', data={'csrf': token}).status_code == 303
    assert client.get('/requests').status_code == 303
    sign_in(client)
    employee.is_active = False
    assert client.get('/requests').status_code == 303
    employee.is_active = True
    employee.role = 'executor'
    assert sign_in(client).status_code == 401


def test_web_requires_secret():
    with pytest.raises(ValueError):
        create_app('replace_with_random_secret')


async def test_dispatch_database_queries():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db
            assert actual.endswith('_test_db')
            try:
                code = uuid4().hex
                employee = Employee(full_name='Тестовый диспетчер', login=code, role='dispatcher', password_hash='test-only')
                user = User(telegram_id=uuid4().int % (2**62)+1, full_name='Тестовый клиент', phone='79900000000')
                category = ServiceCategory(code=code, name='Тестовая категория')
                session.add_all([employee, user, category])
                await session.flush()
                service = Service(code=code, name='Услуга '+code, category_id=category.id)
                session.add(service)
                await session.flush()
                r = await requests.create_request(session, telegram_id=user.telegram_id, service_id=service.id,
                    priority='urgent', comment='Тест', idempotency_key=uuid4())
                assert (await dispatch.employee_by_login(session, code)).id == employee.id
                rows, total, page, pages = await dispatch.list_dispatch_requests(session, status='new', priority='urgent', search=code)
                assert total == 1 and rows[0][0].id == r.id and page == pages == 1
                row, history = await dispatch.request_detail(session, r.id)
                assert row[0].id == r.id and len(history) == 1
                assert history[0][0].new_status_code == 'new'
                employee.is_active = False
                await session.flush()
                assert await dispatch.active_employee(session, employee.id) is None
            finally:
                await session.rollback()
    finally:
        await engine.dispose()


def test_web_action_csrf_and_commit(web, monkeypatch):
    client, _, _ = web
    action = AsyncMock()
    monkeypatch.setattr(dispatch_actions, 'apply_action', action)
    form = {'action': 'take', 'version': '1', 'csrf': 'bad'}
    assert client.post('/requests/42/action', data=form).status_code == 303
    sign_in(client)
    page = client.get('/requests/42')
    assert 'Взять в работу' in page.text
    assert client.post('/requests/42/action', data=form).status_code == 403
    action.assert_not_awaited()
    form['csrf'] = csrf(page)
    response = client.post('/requests/42/action', data=form)
    assert response.status_code == 303 and response.headers['location'] == '/requests/42?saved=1'
    action.assert_awaited_once()
    assert action.call_args.kwargs['actor_id'] == 1
    assert action.call_args.kwargs['expected_version'] == 1
    action.call_args.args[0].commit.assert_awaited_once()


def test_web_action_conflict(web, monkeypatch):
    client, _, _ = web
    sign_in(client)
    action = AsyncMock(side_effect=dispatch_actions.DispatchError('Заявка уже изменена.', 409))
    monkeypatch.setattr(dispatch_actions, 'apply_action', action)
    response = client.post('/requests/42/action', data={'action': 'take', 'version': '1', 'csrf': csrf(client.get('/requests/42'))})
    assert response.status_code == 409 and 'Заявка уже изменена.' in response.text
    action.call_args.args[0].rollback.assert_awaited_once()
    action.call_args.args[0].commit.assert_not_awaited()


def test_archive_listing_and_action_csrf(web, monkeypatch):
    from app.services import request_archive
    client, _, seen = web
    sign_in(client)
    page = client.get('/requests?archive=1&q=example')
    assert page.status_code == 200 and 'Архив заявок' in page.text
    assert seen['archived'] is True and seen['search'] == 'example'
    action = AsyncMock()
    monkeypatch.setattr(request_archive, 'change', action)
    form = {'action': 'archive', 'expected_event': '0', 'csrf': 'bad'}
    assert client.post('/requests/42/archive', data=form).status_code == 403
    action.assert_not_awaited()
    form['csrf'] = csrf(page)
    assert client.post('/requests/42/archive', data=form).status_code == 303
    assert action.call_args.kwargs == dict(request_id=42, actor_id=1, expected_event=0, action='archive')
    action.call_args.args[0].commit.assert_awaited_once()


def test_archive_conflict_is_displayed(web, monkeypatch):
    from app.services import request_archive
    client, _, _ = web
    sign_in(client)
    action = AsyncMock(side_effect=dispatch_actions.DispatchError('Состояние архива изменилось.', 409))
    monkeypatch.setattr(request_archive, 'change', action)
    response = client.post('/requests/42/archive', data={'action':'archive', 'expected_event':'0', 'csrf':csrf(client.get('/requests'))})
    assert response.status_code == 409 and 'Состояние архива изменилось.' in response.text
    action.call_args.args[0].rollback.assert_awaited_once()
    action.call_args.args[0].commit.assert_not_awaited()


def test_bulk_archive_web_permissions_and_csrf(web, monkeypatch):
    from app.services import request_archive
    client, _, seen = web
    bulk = AsyncMock(return_value=2)
    monkeypatch.setattr(request_archive, 'bulk_archive', bulk)
    form = {'csrf': 'bad', 'selected': ['42:0', '43:7'], 'q': 'поиск'}
    assert client.post('/requests/archive-bulk', data=form).status_code == 303
    sign_in(client)
    assert client.post('/requests/archive-bulk', data=form).status_code == 403
    bulk.assert_not_awaited()
    tokens = AsyncMock(return_value={42: 0})
    monkeypatch.setattr(request_archive, 'bulk_tokens', tokens)
    page = client.get('/requests?q=example')
    assert 'Массовое архивирование' in page.text and 'value="42:0"' in page.text
    assert '/static/archive-bulk.js' in page.text
    assert 'Массовое архивирование' not in client.get('/requests?archive=1').text
    form['csrf'] = csrf(page)
    response = client.post('/requests/archive-bulk', data=form)
    assert response.status_code == 303 and response.headers['location'].startswith('/requests?')
    assert bulk.call_args.kwargs == {'actor_id': 1, 'selection': ['42:0', '43:7']}
    bulk.call_args.args[0].commit.assert_awaited_once()


def test_bulk_archive_web_conflict(web, monkeypatch):
    from app.services import request_archive
    client, _, seen = web
    sign_in(client)
    bulk = AsyncMock(side_effect=dispatch_actions.DispatchError('Ни одна заявка не архивирована.', 409))
    monkeypatch.setattr(request_archive, 'bulk_archive', bulk)
    response = client.post('/requests/archive-bulk', data={'csrf': csrf(client.get('/requests')), 'selected': '42:0', 'q': 'example'})
    assert response.status_code == 409 and 'Ни одна заявка не архивирована.' in response.text
    bulk.call_args.args[0].rollback.assert_awaited_once()
    bulk.call_args.args[0].commit.assert_not_awaited()
    assert seen['search'] == 'example'
