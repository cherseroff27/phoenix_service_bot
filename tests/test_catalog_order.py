"""Catalogue order regression tests; database cases use the separate test DB."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, text

from app.config import get_settings
from app.database.models import Employee, Service, ServiceCategory
from app.database.session import create_engine, create_session_factory
from app.services import catalog, catalog_admin as directory
from test_dispatch_web import csrf, sign_in, web  # noqa: F401


@pytest.mark.parametrize('bad', ['', '1,1', '0', '-1', '1,', '1, 2', '١', '9223372036854775808', '1.0', '1,' * 10001])
def test_order_rejects_malformed_ids(bad):
    with pytest.raises(directory.DirectoryError):
        directory.parse_order(bad)


def test_order_exact_bigint_and_snapshot():
    assert directory.parse_order('9007199254740993,9223372036854775807') == [9007199254740993, 9223372036854775807]
    stamp = datetime.now(timezone.utc)
    a = SimpleNamespace(id=1, sort_order=0, name='А', is_active=True, updated_at=stamp)
    b = SimpleNamespace(id=2, sort_order=0, name='Б', is_active=False, updated_at=stamp)
    version = directory.order_version([a,b], 'category', 0)
    assert version != directory.order_version([b,a], 'category', 0)
    assert version != directory.order_version([a], 'category', 0)
    b.is_active = True
    assert version != directory.order_version([a,b], 'category', 0)
    assert version != directory.order_version([a,b], 'service', 7)


def test_order_web_permissions(web):
    client, _, _ = web
    assert client.get('/catalog/order').status_code == 303
    sign_in(client)
    assert client.get('/catalog/order').status_code == 403
    assert client.post('/catalog/order', data=dict(kind='category', category_id=0,
        csrf=csrf(client.get('/requests')), expected_version='old', raw_order='1')).status_code == 403


def test_order_web_save_conflict_and_csrf(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    stamp = datetime.now(timezone.utc)
    items = [SimpleNamespace(id=1, name='Услуга <script>', sort_order=0, is_active=True, updated_at=stamp),
             SimpleNamespace(id=2, name='Скрытая', sort_order=1, is_active=False, updated_at=stamp)]
    monkeypatch.setattr(directory, 'list_categories', AsyncMock(return_value=items))
    monkeypatch.setattr(directory, 'ordered_items', AsyncMock(return_value=items))
    save = AsyncMock()
    monkeypatch.setattr(directory, 'reorder_items', save)
    sign_in(client)
    page = client.get('/catalog/order')
    assert page.status_code == 200 and 'Услуга &lt;script&gt;' in page.text
    assert 'catalog-order.js' in page.text and 'raw-order' in page.text
    assert client.get('/catalog/order?kind=service&category_id=999').status_code == 404
    data = dict(kind='category', category_id=0, csrf='bad', raw_order='2,1',
                expected_version=directory.order_version(items, 'category', 0))
    assert client.post('/catalog/order', data=data).status_code == 403
    save.assert_not_awaited()
    data['csrf'] = csrf(page)
    result = client.post('/catalog/order', data=data)
    assert result.status_code == 303 and 'saved=1' in result.headers['location']
    save.call_args.args[0].commit.assert_awaited_once()
    assert save.call_args.kwargs['raw_order'] == '2,1'
    save.side_effect = directory.DirectoryError('Каталог уже изменён.', 409)
    assert client.post('/catalog/order', data=data).status_code == 409
    save.call_args.args[0].rollback.assert_awaited_once()


async def test_order_database():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db and actual.endswith('_test_db')
            try:
                code = uuid4().hex
                actor = Employee(role='admin', full_name='Тест', login=code, password_hash='test-only')
                session.add(actor)
                await session.flush()
                async def add(kind, name, category_id=0, active='yes'):
                    return await directory.save_item(session, actor_id=actor.id, kind=kind,
                        category_id=category_id, name=name, active=active, sort_order='0', price='')
                cat = await add('category', code+'А')
                other = await add('category', code+'Б')
                a = await add('service', 'Я', cat.id)
                b = await add('service', 'А', cat.id, 'no')
                c = await add('service', 'Б', cat.id)
                foreign = await add('service', 'Другая категория', other.id)
                scope = await directory.ordered_items(session, 'service', cat.id)
                assert [x.id for x in scope] == [a.id,b.id,c.id]
                version = directory.order_version(scope, 'service', cat.id)
                async def reorder(ids, expected=version):
                    await directory.reorder_items(session, actor_id=actor.id, kind='service',
                        category_id=cat.id, expected_version=expected, raw_order=','.join(str(x) for x in ids))
                with pytest.raises(directory.DirectoryError):
                    await reorder([a.id,b.id,foreign.id])
                await reorder([c.id,b.id,a.id])
                assert [x.id for x in await catalog.list_services(session, cat.id)] == [c.id,a.id]
                with pytest.raises(directory.DirectoryError) as err:
                    await reorder([a.id,b.id,c.id])
                assert err.value.status_code == 409
                await session.refresh(b)
                async def edit(item, category_id, active='yes'):
                    await directory.save_item(session, actor_id=actor.id, kind='service', item_id=item.id,
                        expected_updated_at=item.updated_at.isoformat(), category_id=category_id,
                        name=item.name, active=active, sort_order='0', price='')
                await edit(b, cat.id)
                assert [x.id for x in await catalog.list_services(session, cat.id)] == [c.id,b.id,a.id]
                await session.refresh(b)
                await edit(b, other.id)
                assert [x.id for x in await catalog.list_services(session, other.id)] == [foreign.id,b.id]
                # Category order must use the same ordering as the bot, including ties.
                cats = await directory.ordered_items(session, 'category')
                version = directory.order_version(cats, 'category', 0)
                ids = [other.id,cat.id]+[x.id for x in cats if x.id not in (cat.id,other.id)]
                await directory.reorder_items(session, actor_id=actor.id, kind='category', category_id=0,
                    expected_version=version, raw_order=','.join(map(str,ids)))
                assert [x.id for x in await catalog.list_categories(session)][:2] == [other.id,cat.id]
            finally:
                await session.rollback()
    finally:
        await engine.dispose()


async def test_order_concurrent_database():
    settings = get_settings()
    engine = create_engine(testing=True)
    sessions = create_session_factory(engine)
    try:
        async with sessions.begin() as s:
            actual = await s.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db and actual.endswith('_test_db')
            code = uuid4().hex
            actors = [Employee(role='admin', full_name='Тест', login=uuid4().hex,
                               password_hash='test-only') for _ in range(2)]
            cat = ServiceCategory(code=code, name='Тест порядка')
            s.add_all([cat, *actors]); await s.flush()
            items = [Service(category_id=cat.id, code=code+str(i), name=str(i), sort_order=i) for i in range(3)]
            s.add_all(items); await s.flush()
        try:
            async with sessions() as s:
                current = await directory.ordered_items(s, 'service', cat.id)
                version = directory.order_version(current, 'service', cat.id)
            orders = [[items[1].id,items[0].id,items[2].id], [items[2].id,items[1].id,items[0].id]]
            barrier = asyncio.Barrier(2)
            async def submit(actor, ids):
                try:
                    async with sessions.begin() as s:
                        await s.execute(text("SET LOCAL statement_timeout = '10s'"))
                        await s.scalar(text('SELECT pg_backend_pid()'))
                        await barrier.wait()
                        await directory.reorder_items(s, actor_id=actor.id, kind='service',
                            category_id=cat.id, expected_version=version, raw_order=','.join(map(str,ids)))
                    return 'ok'
                except directory.DirectoryError as exc:
                    return exc.status_code
            async with asyncio.timeout(25):
                results = await asyncio.gather(*(submit(a,ids) for a,ids in zip(actors,orders)))
            assert results.count('ok') == 1 and results.count(409) == 1
            async with sessions() as s:
                assert [x.id for x in await catalog.list_services(s, cat.id)] == orders[results.index('ok')]
        finally:
            async with sessions.begin() as s:
                await s.execute(delete(Service).where(Service.category_id == cat.id))
                await s.execute(delete(ServiceCategory).where(ServiceCategory.id == cat.id))
                await s.execute(delete(Employee).where(Employee.id.in_([a.id for a in actors])))
    finally:
        await engine.dispose()
