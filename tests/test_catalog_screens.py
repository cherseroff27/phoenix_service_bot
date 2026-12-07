from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.bot import catalog_screens as views
from app.bot.screens import CatalogAction, CatalogTarget, HOME_BUTTON, Screen


def category(i=1, name='Уборка'):
    return NS(id=i, name=name)


def service(i=1, name='Генеральная уборка', price=Decimal('3500'), unit=None, desc='Уборка помещений'):
    return NS(id=i, name=name, price=price, price_unit=unit, description=desc, category_id=1)


def actions(screen):
    return [b.action.value for row in screen.rows for b in row]


@pytest.mark.parametrize('target,item_id,page,value', [
    (CatalogTarget.ROOT,None,2,'cat:r:2'),
    (CatalogTarget.CATEGORY,7,3,'cat:c:7:3'),
    (CatalogTarget.SERVICE,8,2,'cat:s:8:2'),
    (CatalogTarget.ORDER,2**63-1,0,'req:new:9223372036854775807'),
])
def test_action_wire_format(target,item_id,page,value):
    assert CatalogAction(target,item_id,page).value == value
    assert len(value.encode()) <= 64


@pytest.mark.parametrize('target,item_id,page', [
    ('r',None,0),(CatalogTarget.ROOT,1,0),(CatalogTarget.CATEGORY,None,0),
    (CatalogTarget.SERVICE,0,0),(CatalogTarget.ORDER,2**63,0),
    (CatalogTarget.ORDER,1,1),(CatalogTarget.ROOT,None,-1),
    (CatalogTarget.ROOT,None,10**9),(CatalogTarget.SERVICE,True,0),
])
def test_invalid_actions(target,item_id,page):
    with pytest.raises(ValueError):
        CatalogAction(target,item_id,page)


def test_root_empty_and_page_clamping():
    empty = views.category_list([])
    assert empty.rows == ((HOME_BUTTON,),)
    categories = [category(i,f'Направление {i}') for i in range(1,15)]
    result = views.category_list(categories,99)
    assert 'Страница 3 из 3' in result.text
    assert actions(result) == ['cat:c:13:0','cat:c:14:0','cat:r:1','nav:home']


def test_services_display_prices_and_preserve_navigation():
    items = [service(i,name=f'Услуга {i}',price=None if i==7 else Decimal('1234.50'),unit='час') for i in range(1,19)]
    result = views.service_list(category(9),items,1,2)
    assert 'Страница 2 из 3' in result.text
    assert 'По согласованию' in result.text
    assert '1 234,50 ₽ / час' in result.text
    assert 'Услуга 7' in result.text
    assert actions(result) == [*(f'cat:s:{i}:1' for i in range(7,13)), 'cat:c:9:0','cat:c:9:2','cat:r:2','nav:home']
    assert len(result.rows) == 8


def test_empty_category_keeps_parent_page():
    result = views.service_list(category(9),[],99,2)
    assert 'Пока нет доступных услуг' in result.text
    assert actions(result) == ['cat:r:2','nav:home']


def test_card_has_price_description_and_order_action():
    result = views.service_card(service(9,price=Decimal('3500'),unit='м²'),category(7),1,2)
    assert '3 500 ₽ / м²' in result.text
    assert 'Уборка помещений' in result.text
    assert 'итоговую стоимость' in result.text
    assert actions(result) == ['req:new:9','cat:c:7:1','cat:r:2','nav:home']


def test_card_empty_description_and_literal_markup():
    result = views.service_card(service(name='<b>Уборка</b>',price=None,desc='  '),category())
    assert '<b>Уборка</b>' in result.text
    assert 'По согласованию' in result.text
    assert 'Подробности уточнит диспетчер' in result.text


def test_utf16_long_content_stays_within_transport_limits():
    cat = category(name='🔥'*200)
    items = [service(i,name='🔥'*200,unit='🔥'*100,desc='🔥'*5000) for i in range(1,8)]
    for screen in (views.category_list([category(i,'🔥'*200) for i in range(1,8)]),views.service_list(cat,items),views.service_card(items[0],cat)):
        assert views.units(screen.text) <= 4096
        assert all(views.units(b.text)<=64 for row in screen.rows for b in row)
        assert isinstance(screen,Screen)
    assert 'итоговую стоимость' in views.service_card(items[0],cat).text


@pytest.mark.parametrize('kind', ['category','service'])
def test_unavailable_has_recovery_actions(kind):
    assert actions(views.unavailable(kind)) == ['cat:r:0','nav:home']


async def test_live_service_handler_respects_visibility(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import catalog as handler
    monkeypatch.setattr(handler.catalog,'get_service',AsyncMock(side_effect=[service(1,price=Decimal('10')),None]))
    monkeypatch.setattr(handler.catalog,'get_category',AsyncMock(return_value=category()))
    monkeypatch.setattr(handler.catalog,'list_categories',AsyncMock(return_value=[category()]))
    text,keyboard = await handler.service_view('session',1,0)
    assert '10 ₽' in text
    assert keyboard.inline_keyboard[0][0].callback_data == 'req:new:1'
    text,keyboard = await handler.service_view('session',1,0)
    assert 'недоступна' in text
    assert all(not b.callback_data.startswith('req:new:') for row in keyboard.inline_keyboard for b in row)


async def test_parent_page_for_later_category(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import catalog as handler
    cats = [category(i) for i in range(1,9)]
    monkeypatch.setattr(handler.catalog,'get_category',AsyncMock(return_value=cats[-1]))
    monkeypatch.setattr(handler.catalog,'list_categories',AsyncMock(return_value=cats))
    monkeypatch.setattr(handler.catalog,'list_services',AsyncMock(return_value=[]))
    _,keyboard = await handler.category_view('session',8,0)
    assert keyboard.inline_keyboard[-1][0].callback_data == 'cat:r:1'


def test_all_bot_routers_import():
    pytest.importorskip('aiogram')
    from app.bot.main import router, catalog_router, requests_router
    from app.bot.handlers.catalog import button, markup
    assert router and catalog_router and requests_router
    assert markup([[button('Test', 'req:home')]]).inline_keyboard[0][0].callback_data == 'req:home'
