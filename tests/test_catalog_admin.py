from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.database.models import Employee, User
from app.database.session import create_engine, create_session_factory
from app.services import catalog, catalog_admin as directory, requests
from test_dispatch_web import csrf, sign_in, web  # noqa: F401


def fields(**changes):
    return dict(dict(name='Новая услуга', active='yes', sort_order='10', description='Описание', price='1500,50', price_unit='час'), **changes)


def test_catalog_admin_validation():
    assert directory.clean_fields('service', **fields())['price'] == Decimal('1500.50')
    assert directory.clean_fields('service', **fields(price=''))['price'] is None
    for changes in (dict(name=' '), dict(price='-1'), dict(price='NaN'), dict(sort_order='-1'), dict(active='maybe'), dict(description='x'*3001)):
        with pytest.raises(directory.DirectoryError):
            directory.clean_fields('service', **fields(**changes))


def test_catalog_admin_permissions(web):
    client, actor, _ = web
    assert client.get('/catalog').status_code == 303
    assert client.get('/clients').status_code == 303
    sign_in(client)
    assert actor.role == 'dispatcher'
    assert client.get('/catalog').status_code == 403
    assert client.get('/catalog/service/new').status_code == 403
    assert client.post('/catalog/service/new', data={**fields(), 'csrf':csrf(client.get('/requests'))}).status_code == 403


def test_catalog_admin_forms_and_csrf(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    stamp = datetime.now(timezone.utc)
    cat = SimpleNamespace(id=1, name='Клининг', is_active=True, sort_order=0, updated_at=stamp)
    service = SimpleNamespace(id=2, name='Услуга <script>', description='Описание', is_active=True, sort_order=1, updated_at=stamp, price=Decimal('500'), price_unit='час', category_id=1)
    monkeypatch.setattr(directory, 'list_categories', AsyncMock(return_value=[cat]))
    monkeypatch.setattr(directory, 'list_services', AsyncMock(return_value=([(service, cat.name, True)], 1, 1, 1)))
    monkeypatch.setattr(directory, 'get_item', AsyncMock(return_value=service))
    save = AsyncMock(return_value=service)
    monkeypatch.setattr(directory, 'save_item', save)
    sign_in(client)
    response = client.get('/catalog')
    assert response.status_code == 200 and 'Услуга &lt;script&gt;' in response.text
    token = csrf(client.get('/catalog/service/new'))
    assert client.get('/catalog/category/new').status_code == 200
    form = {**fields(), 'category_id':1, 'csrf':'bad'}
    assert client.post('/catalog/service/new', data=form).status_code == 403
    save.assert_not_awaited()
    form['csrf'] = token
    assert client.post('/catalog/service/new', data=form).headers['location'] == '/catalog/service/2?saved=1'
    save.call_args.args[0].commit.assert_awaited_once()
    save.side_effect = directory.DirectoryError('Карточка уже изменена.', 409)
    assert client.post('/catalog/service/2', data={**form,'expected_updated_at':'old'}).status_code == 409
    save.call_args.args[0].rollback.assert_awaited_once()


def test_client_directory_read_only(web, monkeypatch):
    client, actor, _ = web
    profile = SimpleNamespace(id=1, full_name='Клиент <script>', phone='79900000000', is_active=True, created_at=datetime.now(timezone.utc))
    listing = AsyncMock(return_value=([(profile, 1)], 1, 1, 1))
    monkeypatch.setattr(directory, 'list_clients', listing)
    monkeypatch.setattr(directory, 'client_detail', AsyncMock(return_value=(profile, [], 0, 1, 1)))
    sign_in(client)
    response = client.get('/clients?q=Клиент')
    assert response.status_code == 200 and 'Клиент &lt;script&gt;' in response.text
    assert listing.call_args.kwargs['search'] == 'Клиент'
    assert 'История заявок' in client.get('/clients/1').text
    assert client.post('/clients/1', data={}).status_code == 405


async def test_catalog_admin_database():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db and actual.endswith('_test_db')
            try:
                code = uuid4().hex
                actor = Employee(role='admin', full_name='Тест', login=code, password_hash='test-only')
                user = User(telegram_id=uuid4().int % (2**62)+1, full_name='Клиент '+code, phone='79900000000')
                session.add_all([actor,user]); await session.flush()
                category = await directory.save_item(session, actor_id=actor.id, kind='category', **fields(name=code))
                service = await directory.save_item(session, actor_id=actor.id, kind='service', category_id=category.id, **fields(name=code))
                await session.refresh(service)
                r = await requests.create_request(session, telegram_id=user.telegram_id, service_id=service.id, priority='normal', comment='Тест', idempotency_key=uuid4())
                await directory.save_item(session, actor_id=actor.id, kind='service', item_id=service.id, category_id=category.id, expected_updated_at=service.updated_at.isoformat(), **fields(name=code, price='2000', active='no'))
                assert await catalog.get_service(session, service.id) is None
                assert r.catalog_price_snapshot == Decimal('1500.50')
                rows,total,_,_ = await directory.list_clients(session, search=code)
                assert total == 1 and rows[0][1] == 1
                _, rows, total, _, _ = await directory.client_detail(session,user.id)
                assert total == 1 and rows[0][0].id == r.id
            finally:
                await session.rollback()
    finally:
        await engine.dispose()
