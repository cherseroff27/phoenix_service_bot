from decimal import Decimal
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, func
from app.database.models import ServiceRequest, UrgentCallSettings
from app.services import urgent_call, requests, notifications
from test_dispatch_web import web, csrf, sign_in  # noqa: F401
from test_requests import example  # noqa: F401
from test_repeat_order import State, bot_setup


@pytest.mark.parametrize('raw,expected', [('', None), ('  ', None), ('1500', Decimal('1500')), ('1500,50', Decimal('1500.50')), ('0.01', Decimal('0.01'))])
def test_fee_parse(raw, expected):
    assert urgent_call.parse_fee(raw) == expected


@pytest.mark.parametrize('raw', ['0', '-1', '1.001', 'NaN', '1e3', '10000000000', 'abc'])
def test_fee_invalid(raw):
    with pytest.raises(urgent_call.UrgentCallError):
        urgent_call.parse_fee(raw)


def test_priority_distinction_and_disabled():
    text = urgent_call.priority_text(Decimal('1500'))
    assert 'Доплаты за приоритет нет' in text and '1 500 ₽' in text and 'перенесёт' in text
    assert 'недоступен' in urgent_call.priority_text(None)


def test_paid_snapshot_visible_in_staff_and_customer_cards():
    r = ServiceRequest(id=42, service_name_snapshot='Ремонт', priority='urgent', urgent_call_fee=Decimal('1500'),
        catalog_price_snapshot=Decimal('2500'), catalog_price_unit_snapshot=None, agreed_price=None,
        created_at=datetime.now(timezone.utc), comment='Задача', client_name_snapshot='Клиент', client_phone_snapshot='79900000000')
    assert '+1 500 ₽' in requests.request_text(r, 'Новая')
    assert '+1 500 ₽' in notifications.staff_message(r)
    assert '+1 500 ₽' in notifications.client_message(r, 'Новая', 'request.status_changed')
    r.urgent_call_fee = None
    assert 'Внеочередной вызов' not in requests.request_text(r, 'Новая')
    assert 'Внеочередной вызов' not in notifications.staff_message(r)


def test_urgent_call_admin_permissions_csrf(web, monkeypatch):
    client, employee, _ = web
    read = AsyncMock(return_value=NS(fee=Decimal('1500'), revision=7))
    save = AsyncMock()
    monkeypatch.setattr(urgent_call, 'get_settings', read)
    monkeypatch.setattr(urgent_call, 'save_settings', save)
    assert client.get('/urgent-call').status_code == 303
    sign_in(client)
    assert client.get('/urgent-call').status_code == 403
    assert client.post('/urgent-call', data={'csrf':'bad','revision':7,'fee':'1000'}).status_code == 403
    read.assert_not_awaited(); save.assert_not_awaited()
    employee.role = 'admin'
    page = client.get('/urgent-call')
    assert page.status_code == 200 and '1500' in page.text
    assert client.post('/urgent-call', data={'csrf':'bad','revision':7,'fee':'1000'}).status_code == 403
    save.assert_not_awaited()
    assert client.post('/urgent-call', data={'csrf':csrf(page),'revision':7,'fee':'1000'}).status_code == 303
    assert save.call_args.kwargs == {'actor_id':1,'expected_revision':7,'raw_fee':'1000'}


async def test_fee_rejects_nonadmin_service():
    session = NS(scalar=AsyncMock(return_value=NS(role='dispatcher',is_active=True)), execute=AsyncMock())
    with pytest.raises(urgent_call.UrgentCallError, match='Доступ'):
        await urgent_call.save_settings(session, actor_id=1, expected_revision=0, raw_fee='1500')
    session.execute.assert_not_awaited()


async def test_fee_stale_settings():
    current = NS(revision=3, fee=Decimal('1500'))
    session = NS(scalar=AsyncMock(side_effect=[NS(id=1,role='admin',is_active=True),current]), execute=AsyncMock(),flush=AsyncMock())
    with pytest.raises(urgent_call.UrgentCallError, match='изменились'):
        await urgent_call.save_settings(session, actor_id=1, expected_revision=2, raw_fee='2000')
    assert current.fee == Decimal('1500')
    session.flush.assert_not_awaited()


@pytest.mark.parametrize('choice,fee,expected_priority,expected_fee', [('urgent',Decimal('1500'),'urgent',None),('normal',Decimal('1500'),'normal',None),('paid',Decimal('1500'),'urgent',Decimal('1500'))])
async def test_bot_explicit_choice(monkeypatch, choice, fee, expected_priority, expected_fee):
    bot, factory, message, query = bot_setup(monkeypatch)
    monkeypatch.setattr(bot.legal_flow,'require',AsyncMock(return_value=True))
    monkeypatch.setattr(bot.urgent_call,'get_fee',AsyncMock(return_value=fee))
    monkeypatch.setattr(bot,'edit_view',AsyncMock())
    key='a'*32
    state=State(bot.RequestDraft.priority,{'key':key,'offered_urgent_fee':fee})
    query.data=f'req:p:{key}:{choice}'
    await bot.request_callback(query,state,factory)
    assert state.data['priority']==expected_priority and state.data['urgent_call_fee']==expected_fee
    assert await state.get_state()==bot.RequestDraft.comment.state


@pytest.mark.parametrize('live_fee', [None,Decimal('2000')])
async def test_bot_stale_fee_selection(monkeypatch, live_fee):
    bot,factory,message,query=bot_setup(monkeypatch)
    monkeypatch.setattr(bot.legal_flow,'require',AsyncMock(return_value=True))
    monkeypatch.setattr(bot.urgent_call,'get_fee',AsyncMock(return_value=live_fee))
    key='a'*32
    state=State(bot.RequestDraft.priority,{'key':key,'offered_urgent_fee':Decimal('1500')})
    query.data=f'req:p:{key}:paid'
    await bot.request_callback(query,state,factory)
    assert state.data['key']!=key and state.data['urgent_call_fee'] is None
    assert await state.get_state()==bot.RequestDraft.priority.state
    keyboard=message.edit_text.await_args.kwargs['reply_markup']
    assert any(b.callback_data.endswith(':paid') for row in keyboard.inline_keyboard for b in row)==(live_fee is not None)


async def test_urgent_call_database(example):
    session,user,_,_,service,employee,_=example
    employee.role='admin'
    await session.flush()
    config=await urgent_call.get_settings(session)
    rev=config.revision if config else 0
    await urgent_call.save_settings(session,actor_id=employee.id,expected_revision=rev,raw_fee='1500')
    async def create(key, priority='urgent', fee=None):
        return await requests.create_request(session,telegram_id=user.telegram_id,service_id=service.id,priority=priority,
            comment='Проверка опции',idempotency_key=key,urgent_call_fee=fee)
    free=await create(uuid4())
    assert free.urgent_call_fee is None
    key=uuid4()
    paid=await create(key,fee=Decimal('1500'))
    assert paid.urgent_call_fee==Decimal('1500')
    assert (await create(key,fee=Decimal('1500'))).id==paid.id
    await urgent_call.save_settings(session,actor_id=employee.id,expected_revision=rev+1,raw_fee='2000')
    with pytest.raises(requests.UrgentCallChanged):
        await create(uuid4(),fee=Decimal('1500'))
    with pytest.raises(requests.RequestError):
        await create(uuid4(),priority='normal',fee=Decimal('2000'))
    assert (await create(key,fee=Decimal('1500'))).urgent_call_fee==Decimal('1500')
    await urgent_call.save_settings(session,actor_id=employee.id,expected_revision=rev+2,raw_fee='')
    with pytest.raises(requests.UrgentCallChanged):
        await create(uuid4(),fee=Decimal('2000'))
    assert await session.scalar(select(func.count()).select_from(ServiceRequest).where(ServiceRequest.idempotency_key==key))==1


async def test_bot_fee_changed_before_final_confirmation(monkeypatch):
    from contextlib import asynccontextmanager
    bot, factory, message, query = bot_setup(monkeypatch)
    @asynccontextmanager
    async def begin(): yield 'write'
    class Factory:
        def __call__(self): return factory()
    sessions=Factory(); sessions.begin=begin
    monkeypatch.setattr(bot.legal_flow,'require',AsyncMock(return_value=True))
    monkeypatch.setattr(bot.consents,'eligible',AsyncMock(return_value=True))
    monkeypatch.setattr(bot.urgent_call,'get_fee',AsyncMock(return_value=Decimal('2000')))
    create=AsyncMock(side_effect=requests.UrgentCallChanged('Цена изменилась'))
    monkeypatch.setattr(requests,'create_request',create)
    key='a'*32
    state=State(bot.RequestDraft.confirm,{'key':key,'service_id':12,'priority':'urgent','comment':'Задача',
        'urgent_call_fee':Decimal('1500'),'idempotency_key':'b'*32,'catalog_snapshot':('Услуга',Decimal('2500'),None)})
    query.data=f'req:ok:{key}'
    await bot.request_callback(query,state,sessions)
    assert create.call_args.kwargs['urgent_call_fee']==Decimal('1500')
    assert state.data['key']!=key and state.data['urgent_call_fee'] is None
    assert state.data['offered_urgent_fee']==Decimal('2000')
    assert state.data['idempotency_key']=='b'*32
    assert await state.get_state()==bot.RequestDraft.priority.state
    await bot.request_callback(query,state,sessions)
    create.assert_awaited_once()
