from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.database.models import Employee
from app.database.session import create_engine, create_session_factory
from app.services import employees
from app.services.passwords import verify_password
from test_dispatch_web import csrf, sign_in, web  # noqa: F401


def fields(**changes):
    values = dict(full_name='Тестовый сотрудник', phone='79900000000', specialization='Сантехника',
                  login='staff-test', password='test-password-123', repeat_password='test-password-123')
    values.update(changes)
    return values


def test_employee_validation():
    assert employees.clean_fields(role='dispatcher', creating=True, **fields(login=' Staff.TEST '))['login'] == 'staff.test'
    for change in (dict(full_name=' '), dict(phone='123'), dict(login='bad login'),
                   dict(password='short', repeat_password='short'), dict(repeat_password='different')):
        with pytest.raises(employees.EmployeeError):
            employees.clean_fields(role='dispatcher', creating=True, **fields(**change))
    with pytest.raises(employees.EmployeeError):
        employees.clean_fields(role='admin', creating=True, **fields())
    with pytest.raises(employees.EmployeeError):
        employees.clean_fields(role='executor', creating=True, **fields())
    result = employees.clean_fields(role='executor', creating=True, **fields(login='', password='', repeat_password=''))
    assert result['login'] is None


def test_employee_web_permissions(web):
    client, actor, _ = web
    assert client.get('/employees').status_code == 303
    assert client.get('/employees/new').status_code == 303
    sign_in(client)
    assert actor.role == 'dispatcher'
    assert client.get('/employees').status_code == 403
    assert client.get('/employees/1').status_code == 403
    token = csrf(client.get('/requests'))
    assert client.post('/employees/new', data={**fields(), 'role':'dispatcher', 'csrf':token}).status_code == 403
    assert client.post('/employees/1', data={**fields(), 'active':'yes', 'expected_updated_at':'x', 'csrf':token}).status_code == 403


def test_employee_web_list_and_form(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    member = SimpleNamespace(id=12, full_name='Мастер <script>', role='executor', phone=None,
                             specialization='Сантехника', login=None, is_active=True,
                             updated_at=datetime.now(timezone.utc))
    listing = AsyncMock(return_value=([member], 1, 1, 1))
    monkeypatch.setattr(employees, 'list_employees', listing)
    monkeypatch.setattr(employees, 'get_employee', AsyncMock(return_value=member))
    sign_in(client)
    result = client.get('/employees', params={'q':'мастер','role':'executor','activity':'active'})
    assert result.status_code == 200 and 'Мастер &lt;script&gt;' in result.text
    assert listing.call_args.kwargs == {'search':'мастер','role':'executor','activity':'active','page':1}
    result = client.get('/employees/new?role=dispatcher')
    assert result.status_code == 200 and 'name="password"' in result.text
    result = client.get('/employees/12')
    assert result.status_code == 200 and 'name="password"' not in result.text
    assert 'name="expected_updated_at"' in result.text
    assert client.get('/employees/new?role=admin').status_code == 400


def test_employee_web_create_update_and_csrf(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    member = SimpleNamespace(id=12, full_name='Мастер', role='executor', phone=None,
                             specialization=None, login=None, is_active=True,
                             updated_at=datetime.now(timezone.utc))
    creator = AsyncMock(return_value=member)
    updater = AsyncMock(return_value=member)
    monkeypatch.setattr(employees, 'create_employee', creator)
    monkeypatch.setattr(employees, 'edit_employee', updater)
    monkeypatch.setattr(employees, 'get_employee', AsyncMock(return_value=member))
    sign_in(client)
    token = csrf(client.get('/employees/new'))
    form = {**fields(), 'role':'dispatcher', 'csrf':'bad'}
    assert client.post('/employees/new', data=form).status_code == 403
    creator.assert_not_awaited()
    form['csrf'] = token
    result = client.post('/employees/new', data=form)
    assert result.status_code == 303 and result.headers['location'] == '/employees/12?saved=1'
    creator.call_args.args[0].commit.assert_awaited_once()
    edit = {**fields(login='',password='',repeat_password=''), 'csrf':token, 'active':'no',
            'expected_updated_at':member.updated_at.isoformat()}
    assert client.post('/employees/12', data=edit).status_code == 303
    assert updater.call_args.kwargs['active'] is False
    assert updater.call_args.kwargs['actor_id'] == actor.id
    updater.call_args.args[0].commit.assert_awaited_once()
    updater.side_effect = employees.EmployeeError('Карточка уже изменена.',409)
    result = client.post('/employees/12', data=edit)
    assert result.status_code == 409 and 'Карточка уже изменена.' in result.text
    updater.call_args.args[0].rollback.assert_awaited_once()


async def test_employee_database_management():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db
            assert actual.endswith('_test_db')
            try:
                code = uuid4().hex
                admin = Employee(role='admin', full_name='Тестовый админ', login=code, password_hash='test-only')
                session.add(admin)
                await session.flush()
                member = await employees.create_employee(session, actor_id=admin.id, role='dispatcher', **fields(login=code+'-d', password='abc123', repeat_password='abc123'))
                assert member.is_active and verify_password('abc123', member.password_hash)
                master = await employees.create_employee(session, actor_id=admin.id, role='executor',
                    **fields(full_name='Мастер '+code, login='', password='', repeat_password=''))
                assert master.login is None and master.password_hash is None
                await session.refresh(master)
                rows,total,_,_ = await employees.list_employees(session, search=code, role='executor')
                assert total == 1 and rows[0].id == master.id
                with pytest.raises(employees.EmployeeError, match='Карточка уже изменена'):
                    await employees.edit_employee(session, actor_id=admin.id, employee_id=master.id,
                        expected_updated_at='stale', active=False, **fields(login='',password='',repeat_password=''))
                await employees.edit_employee(session, actor_id=admin.id, employee_id=master.id,
                    expected_updated_at=master.updated_at.isoformat(), active=False,
                    **fields(full_name='Мастер '+code, login='',password='',repeat_password=''))
                assert not master.is_active
                with pytest.raises(employees.EmployeeError, match='только администратору'):
                    await employees.create_employee(session, actor_id=member.id, role='executor',
                        **fields(login='',password='',repeat_password=''))
            finally:
                await session.rollback()
    finally:
        await engine.dispose()


def test_employee_session_revoked_after_edit(web):
    client, actor, _ = web
    actor.role = 'admin'
    actor.updated_at = datetime(2026, 12, 4, tzinfo=timezone.utc)
    sign_in(client)
    assert client.get('/requests').status_code == 200
    actor.updated_at = datetime(2026, 12, 5, tzinfo=timezone.utc)
    assert client.get('/requests').status_code == 303
    assert sign_in(client).status_code == 303
