"""Inline sorting uses the complete category and existing catalogue write guard."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from app.services import catalog_admin as directory
from test_dispatch_web import csrf, sign_in, web  # noqa: F401
from test_premium_directory import data, FormFields


def test_inline_full_category_ignores_search_and_pagination(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    categories, services, *_ = data(monkeypatch)
    services += [NS(id=i, name=f'Услуга {i}', sort_order=i, is_active=True,
                    updated_at=datetime(2026, 12, 8, tzinfo=timezone.utc),
                    price=Decimal('500'), price_unit=None, category_id=1) for i in range(5, 28)]
    directory.ordered_items.return_value = services
    sign_in(client)
    response = client.get('/catalog?category_id=1&order=1&q=abc&page=2')
    assert response.status_code == 200
    html = response.text
    assert 'dir-sort-table' in html and 'id="order-list"' in html
    assert 'data-id="27"' in html and 'data-active="no"' in html
    assert 'Уборка &lt;script&gt;' in html
    assert 'value="' + ','.join(str(s.id) for s in services) + '"' in html
    assert directory.order_version(services, 'service', 1) in html
    assert {'csrf','kind','category_id','expected_version','raw_order'} <= FormFields(html).names
    assert 'name="q"' not in html and 'aria-label="Страницы"' not in html
    directory.list_services.assert_not_awaited()
    directory.ordered_items.assert_awaited_once()
    assert directory.ordered_items.call_args.args[1:] == ('service', 1)


def test_inline_order_save_and_csrf(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    _, services, *_ = data(monkeypatch)
    save = AsyncMock()
    monkeypatch.setattr(directory, 'reorder_items', save)
    sign_in(client)
    page = client.get('/catalog?category_id=1&order=1')
    payload = dict(kind='service', category_id=1, csrf='bad', raw_order='4,3',
                   expected_version=directory.order_version(services, 'service', 1))
    assert client.post('/catalog', data=payload).status_code == 403
    save.assert_not_awaited()
    payload['csrf'] = csrf(page)
    assert client.post('/catalog', data={**payload, 'kind':'category', 'category_id':0}).status_code == 400
    save.assert_not_awaited()
    result = client.post('/catalog', data=payload)
    assert result.status_code == 303
    assert result.headers['location'] == '/catalog?category_id=1&order=1&saved=1'
    assert save.call_args.kwargs == dict(actor_id=actor.id, kind='service', category_id=1,
        expected_version=payload['expected_version'], raw_order='4,3')
    save.call_args.args[0].commit.assert_awaited_once()
    assert 'Порядок сохранён' in client.get(result.headers['location']).text


def test_inline_conflict_returns_current_order(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    _, services, *_ = data(monkeypatch)
    save = AsyncMock(side_effect=directory.DirectoryError('Каталог уже изменён.', 409))
    monkeypatch.setattr(directory, 'reorder_items', save)
    sign_in(client)
    page = client.get('/catalog?category_id=1&order=1')
    directory.ordered_items.return_value = list(reversed(services))
    result = client.post('/catalog', data=dict(kind='service', category_id=1, csrf=csrf(page),
        raw_order='3,4', expected_version='old'))
    assert result.status_code == 409
    assert 'Каталог уже изменён.' in result.text and 'dir-sort-table' in result.text
    assert 'value="4,3"' in result.text
    assert directory.order_version(list(reversed(services)), 'service', 1) in result.text
    save.call_args.args[0].rollback.assert_awaited_once()
    save.call_args.args[0].commit.assert_not_awaited()


def test_inline_order_permissions_and_missing_category(web, monkeypatch):
    client, actor, _ = web
    data(monkeypatch)
    assert client.get('/catalog?category_id=1&order=1').status_code == 303
    sign_in(client)
    assert client.get('/catalog?category_id=1&order=1').status_code == 403
    assert client.post('/catalog', data=dict(kind='service', category_id=1, csrf=csrf(client.get('/requests')),
        raw_order='4,3', expected_version='old')).status_code == 403
    actor.role = 'admin'
    assert client.get('/catalog?category_id=0&order=1').status_code == 404
    assert client.get('/catalog?category_id=999&order=1').status_code == 404
    directory.ordered_items.assert_not_awaited()


def test_inline_empty_category_and_disabled_parent(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    data(monkeypatch)
    sign_in(client)
    html = client.get('/catalog?category_id=2&order=1').text
    assert 'data-parent-active="no"' in html and 'Категория отключена' in html
    directory.ordered_items.return_value = []
    html = client.get('/catalog?category_id=2&order=1').text
    assert 'Услуги не найдены' in html and 'id="order-form"' not in html
