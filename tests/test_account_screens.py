from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.bot import account_screens as account, legal_screens as ls, screens
from app.bot.catalog_screens import units
from app.database.models import ServiceRequest


def example(**kwargs):
    fields = dict(id=123, status_code='agreed', priority='urgent',
                  service_name_snapshot='Уборка', catalog_price_snapshot=Decimal('3500'),
                  catalog_price_unit_snapshot='час', agreed_price=Decimal('5000'),
                  urgent_call_fee=Decimal('1500'), created_at=datetime(2026,12,7,10,tzinfo=timezone.utc),
                  scheduled_at=datetime(2026,12,8,10,tzinfo=timezone.utc), comment='Описание <&>',
                  internal_comment='SECRET', rejection_reason='PRIVATE', client_phone_snapshot='79900000000')
    fields.update(kwargs)
    return ServiceRequest(**fields)


def actions(screen):
    return [b.action.value for row in screen.rows for b in row]


@pytest.mark.parametrize('history', [True,False])
def test_history_screen_paging(history):
    screen = account.history_screen([(example(id=i), 'Согласована') for i in range(1,6)],1,3,history=history)
    suffix = 'h' if history else 'a'
    assert len(screen.rows) == 8
    assert f'req:d:1:1:{suffix}' in actions(screen)
    assert f'req:l:0:{suffix}' in actions(screen)
    assert f'req:l:2:{suffix}' in actions(screen)
    assert 'Страница 2 из 3' in screen.text
    assert '+1 500 ₽' in screen.text
    assert all(len(a.encode()) <= 64 for a in actions(screen))


@pytest.mark.parametrize('history', [True,False])
def test_empty_screen(history):
    screen = account.history_screen([],0,1,history=history)
    assert 'нет' in screen.text
    assert 'nav:catalog' in actions(screen)
    assert 'nav:home' in actions(screen)
    assert len(screen.rows) == 2


@pytest.mark.parametrize('terminal', [True,False])
def test_detail_is_public_and_uses_snapshot(terminal):
    screen = account.detail_screen(example(), 'Согласована', 2, True, terminal=terminal)
    for text in ('ФН-000123', '3 500 ₽ / час', '5 000 ₽', '1 500 ₽', '08.12.2026 13:00', 'Описание <&>'):
        assert text in screen.text
    for text in ('SECRET','PRIVATE','79900000000'):
        assert text not in screen.text
    assert ('req:repeat:123' in actions(screen)) == terminal
    assert 'req:d:123:2:h' in actions(screen)
    assert 'req:l:2:h' in actions(screen)


def test_free_urgent_not_paid():
    screen = account.detail_screen(example(urgent_call_fee=None, scheduled_at=None, agreed_price=None), 'Новая',0,False,terminal=False)
    assert 'Приоритет: Срочно' in screen.text
    assert 'не выбран' in screen.text
    assert 'уточняется' in screen.text
    assert 'Итоговую стоимость согласует диспетчер' in screen.text


def test_long_unicode_comment_reachable_without_truncation():
    r = example(comment='🔥'*2000)
    detail = account.detail_screen(r,'Согласована',0,False,terminal=False)
    assert units(detail.text) <= 4096
    assert 'req:c:123:0:a' in actions(detail)
    comment = account.comment_screen(r,0,False)
    assert comment.text.endswith(r.comment)
    assert units(comment.text) <= 4096
    assert 'req:d:123:0:a' in actions(comment)


@pytest.mark.parametrize('target,kwargs', [(screens.RequestTarget.LIST,{'item_id':1}), (screens.RequestTarget.DETAIL,{'item_id':0}), (screens.RequestTarget.COMMENT,{'item_id':2**63}), (screens.RequestTarget.REPEAT,{'item_id':1,'history':True}), (screens.RequestTarget.LIST,{'page':-1})])
def test_request_action_validation(target,kwargs):
    with pytest.raises(ValueError):
        screens.RequestAction(target,**kwargs)


@pytest.mark.parametrize('registered,consent',[(False,False),(True,False),(False,True),(True,True)])
def test_legal_menu_navigation(registered,consent):
    screen = ls.menu_screen(registered=registered,has_consent=consent,versions={'terms':3,'privacy':None,'consent':1})
    assert 'редакция №3' in screen.text and 'не опубликовано' in screen.text
    assert ('nav:home' in actions(screen)) == registered
    assert ('legal:withdraw' in actions(screen)) == consent
    assert 'legal:status' in actions(screen)
    assert ('nav:home' in actions(ls.status_screen('Мои подтверждения',registered=registered))) == registered
    assert 'legal:menu' in actions(ls.status_screen('Мои подтверждения',registered=registered))


@pytest.mark.parametrize('chat,current,prompt,data,allowed',[
    (42,None,None,'legal:menu',True),
    (43,None,None,'legal:menu',False),
    (42,'RequestDraft:confirm',None,'legal:menu',False),
    (42,None,{'continuation':'order','nonce':'x'},'legal:menu',False),
    (42,None,{'continuation':'order','nonce':'x'},'legal:back:x',False),
    (42,None,{'continuation':'menu','nonce':'x'},'legal:back:x',True),
    (42,None,{'continuation':'menu','nonce':'x'},'legal:back:y',False),
    (42,None,None,'legal:back:x',False),
])
async def test_legal_back_guards(monkeypatch,chat,current,prompt,data,allowed):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    monkeypatch.setattr(client,'Message',NS)
    menu = AsyncMock()
    monkeypatch.setattr(client.legal_flow,'show_menu',menu)
    query = NS(message=NS(chat=NS(type='private',id=chat)),from_user=NS(id=42),data=data,answer=AsyncMock())
    state = NS(get_state=AsyncMock(return_value=current),get_data=AsyncMock(return_value={'legal_prompt':prompt}))
    await client.legal_back(query,state,None)
    assert menu.await_count == int(allowed)


@pytest.mark.parametrize('data',['req:d:123:0:a','req:c:123:0:a'])
async def test_private_request_view_checks_ownership(monkeypatch,data):
    pytest.importorskip('aiogram')
    from app.bot.handlers import requests as bot
    monkeypatch.setattr(bot,'Message',NS)
    monkeypatch.setattr(bot,'active_user',AsyncMock(return_value=True))
    get = AsyncMock(return_value=None)
    monkeypatch.setattr(bot.requests,'get_request',get)
    edit = AsyncMock()
    monkeypatch.setattr(bot,'edit_view',edit)
    @asynccontextmanager
    async def sessions(): yield 'session'
    state = NS(get_state=AsyncMock(return_value=None),get_data=AsyncMock(return_value={}))
    query = NS(message=NS(chat=NS(type='private',id=42)),from_user=NS(id=42),data=data,answer=AsyncMock())
    await bot.request_callback(query,state,sessions)
    get.assert_awaited_once_with('session',42,123)
    assert 'не найдена' in edit.await_args.args[1]
