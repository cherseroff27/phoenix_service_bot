from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from app.bot import wizard_screens as ws
from app.bot.screens import WizardAction, WizardTarget as T
from app.bot.catalog_screens import units
from test_repeat_order import State, bot_setup

KEY = 'a' * 32


def service(price=Decimal('2500')):
    return NS(id=12, name='Услуга', price=price, price_unit='час', category_id=1)


def actions(screen):
    return [b.action.value for row in screen.rows for b in row]


@pytest.mark.parametrize('fee,expected', [(None, False), (Decimal('1500'), True)])
def test_priority_screen_choices(fee, expected):
    screen = ws.priority_screen(KEY, fee, 'Услуга', repeat=True, price='2 500 ₽')
    assert 'Шаг 1 из 3' in screen.text and '2 500 ₽' in screen.text
    assert 'Доплаты за приоритет нет' in screen.text
    assert (f'req:p:{KEY}:paid' in actions(screen)) == expected
    assert f'req:back:{KEY}' in actions(screen)
    assert f'req:cancel:{KEY}' in actions(screen)
    assert all(len(a.encode()) <= 64 for a in actions(screen))


@pytest.mark.parametrize('target,nonce', [('unknown', KEY), (T.ORDER_CONFIRM, 'x'*32), (T.PROFILE_CONFIRM, 'a'*31)])
def test_wizard_rejects_invalid_actions(target, nonce):
    with pytest.raises(ValueError):
        WizardAction(target, nonce)


def test_review_shows_fee_and_preserves_comment():
    screen = ws.confirmation_screen(KEY, service(), {'priority':'urgent','urgent_call_fee':Decimal('1500')}, '<задача>')
    assert 'Шаг 3 из 3' in screen.text and '+1 500 ₽' in screen.text and '<задача>' in screen.text
    assert f'req:priority:{KEY}' in actions(screen) and f'req:edit:{KEY}' in actions(screen)
    assert f'req:ok:{KEY}' in actions(screen)


def test_large_comment_is_not_truncated_silently():
    screen = ws.confirmation_screen(KEY, service(), {'priority':'normal'}, '🔥'*2000)
    assert ws.comment_separate(screen) and units(screen.text) <= 4096


@pytest.mark.parametrize('step', ['name','phone','confirm'])
def test_profile_steps(step):
    screen = ws.profile_screen(step, KEY, {'full_name':'Тест Клиент','phone':'79900000000'})
    assert f'Шаг {dict(name=1,phone=2,confirm=3)[step]} из 3' in screen.text
    assert f'reg:stop:{KEY}' in actions(screen)
    assert (f'reg:save:{KEY}' in actions(screen)) == (step=='confirm')
    if step == 'phone':
        assert all(v in screen.text for v in ('+79901234567', '79901234567', '89901234567', '9901234567'))
    if step == 'confirm':
        assert '79900000000' in screen.text and f'reg:phone:{KEY}' in actions(screen)


async def test_order_edit_priority_retains_comment_and_invalidates_old_confirmation(monkeypatch):
    bot,factory,message,query=bot_setup(monkeypatch)
    monkeypatch.setattr(bot.legal_flow,'require',AsyncMock(return_value=True))
    monkeypatch.setattr(bot.urgent_call,'get_fee',AsyncMock(return_value=Decimal('1500')))
    monkeypatch.setattr(bot.catalog,'get_service',AsyncMock(return_value=service()))
    state=State(bot.RequestDraft.confirm,{'key':KEY,'service_id':12,'priority':'normal','comment':'Задача',
        'idempotency_key':'b'*32,'catalog_snapshot':('Услуга',Decimal('2500'),'час')})
    query.data=f'req:priority:{KEY}'
    await bot.request_callback(query,state,factory)
    assert await state.get_state()==bot.RequestDraft.priority.state
    assert state.data['comment']=='Задача' and state.data['key']!=KEY
    query.data=f'req:p:{state.data["key"]}:paid'
    await bot.request_callback(query,state,factory)
    assert await state.get_state()==bot.RequestDraft.confirm.state
    assert state.data['comment']=='Задача' and state.data['urgent_call_fee']==Decimal('1500')
    assert state.data['idempotency_key']=='b'*32
    assert '+1 500 ₽' in message.edit_text.await_args.args[0]
    create=AsyncMock(); monkeypatch.setattr(bot.requests,'create_request',create)
    query.data=f'req:ok:{KEY}'
    await bot.request_callback(query,state,factory)
    create.assert_not_awaited()


async def test_order_comment_edit_rotates_key_and_cancel(monkeypatch):
    bot,factory,message,query=bot_setup(monkeypatch)
    monkeypatch.setattr(bot.legal_flow,'require',AsyncMock(return_value=True))
    state=State(bot.RequestDraft.confirm,{'key':KEY,'service_id':12,'priority':'normal','comment':'Задача'})
    query.data=f'req:edit:{KEY}'
    await bot.request_callback(query,state,factory)
    assert await state.get_state()==bot.RequestDraft.comment.state and state.data['key']!=KEY
    query.data=f'req:cancel:{KEY}'
    await bot.request_callback(query,state,factory)
    assert await state.get_state()==bot.RequestDraft.comment.state
    query.data=f'req:cancel:{state.data["key"]}'
    await bot.request_callback(query,state,factory)
    assert state.data=={} and await state.get_state() is None
    assert 'Феникс Сервис' in message.edit_text.await_args.args[0]


async def test_order_back_to_repeat_history(monkeypatch):
    bot,factory,message,query=bot_setup(monkeypatch)
    history=AsyncMock(return_value=('История',None))
    monkeypatch.setattr(bot,'history_view',history)
    state=State(bot.RequestDraft.priority,{'key':KEY,'repeat':True,'service_id':12})
    query.data=f'req:back:{KEY}'
    await bot.request_callback(query,state,factory)
    history.assert_awaited_once_with('session',42,0,history=True)
    assert state.data=={} and await state.get_state() is None


async def test_order_long_comment_sent_whole(monkeypatch):
    bot,_,message,_=bot_setup(monkeypatch)
    state=State(bot.RequestDraft.comment,{'key':KEY,'priority':'normal'})
    comment='🔥'*2000
    await bot.show_confirmation(message,state,service(),state.data,comment)
    assert message.answer.await_count==2
    assert message.answer.await_args_list[0].args[0]=='Комментарий:\n'+comment
    assert state.data['comment']==comment and await state.get_state()==bot.RequestDraft.confirm.state


async def test_order_pending_legal_prompt_blocks_start(monkeypatch):
    bot,factory,message,query=bot_setup(monkeypatch)
    require=AsyncMock(return_value=True); monkeypatch.setattr(bot.legal_flow,'require',require)
    state=State(data={'legal_prompt':{'nonce':'x'}})
    query.data='req:new:12'
    await bot.request_callback(query,state,factory)
    require.assert_not_awaited()
    assert state.data['legal_prompt']['nonce']=='x'


@pytest.mark.parametrize('phone_input', ['79900000000', '+79900000000', '9900000000', '89900000000', '+7 (990) 000-00-00'])
async def test_registration_review_then_explicit_save_uses_client_not_bot(monkeypatch, phone_input):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    monkeypatch.setattr(client,'Message',NS)
    monkeypatch.setattr(client.legal_flow,'require',AsyncMock(return_value=True))
    monkeypatch.setattr(client.consents,'eligible',AsyncMock(return_value=True))
    save=AsyncMock(return_value=NS(is_active=True)); monkeypatch.setattr(client,'save_profile',save)
    @asynccontextmanager
    async def begin(): yield 'write'
    factory=NS(begin=begin)
    state=State(client.Registration.phone,{'full_name':'Тест Клиент','editing':False,'reg_key':KEY})
    typed=NS(from_user=NS(id=42),text=phone_input,answer=AsyncMock())
    await client.receive_phone(typed,state,factory)
    save.assert_not_awaited()
    assert await state.get_state()==client.Registration.confirm.state
    assert state.data['phone']=='79900000000'
    botmsg=NS(from_user=NS(id=900),chat=NS(id=42,type='private'),answer=AsyncMock(),edit_text=AsyncMock())
    query=NS(message=botmsg,from_user=NS(id=42),data=f'reg:save:{KEY}',answer=AsyncMock())
    await client.registration_callback(query,state,factory)
    save.assert_not_awaited()
    query.data=f'reg:save:{state.data["reg_key"]}'
    await client.registration_callback(query,state,factory)
    assert save.call_args.kwargs['telegram_id']==42 and save.call_args.kwargs['phone']=='79900000000'
    assert await state.get_state() is None and state.data=={}
    await client.registration_callback(query,state,factory)
    save.assert_awaited_once()


async def test_registration_name_edit_keeps_phone(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    monkeypatch.setattr(client,'Message',NS)
    monkeypatch.setattr(client.legal_flow,'require',AsyncMock(return_value=True))
    save=AsyncMock(); monkeypatch.setattr(client,'save_profile',save)
    state=State(client.Registration.confirm,{'full_name':'Старое Имя','phone':'79900000000','phone_source':'manual','reg_key':KEY})
    message=NS(chat=NS(type='private',id=42),from_user=NS(id=42),answer=AsyncMock(),edit_text=AsyncMock(),text='Новое Имя')
    query=NS(message=message,from_user=NS(id=42),data=f'reg:name:{KEY}',answer=AsyncMock())
    await client.registration_callback(query,state,None)
    assert await state.get_state()==client.Registration.full_name.state
    await client.receive_name(message,state,None)
    assert await state.get_state()==client.Registration.confirm.state
    assert state.data['full_name']=='Новое Имя' and state.data['phone']=='79900000000'
    save.assert_not_awaited()


async def test_registration_contact_confirmation_and_cross_chat_guard(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    monkeypatch.setattr(client,'Message',NS)
    monkeypatch.setattr(client.legal_flow,'require',AsyncMock(return_value=True))
    state=State(client.Registration.phone,{'full_name':'Тест Клиент','reg_key':KEY})
    message=NS(chat=NS(type='private',id=42),from_user=NS(id=42),answer=AsyncMock(),contact=NS(phone_number='+7 990 000 00 00',user_id=43))
    await client.receive_contact(message,state,None)
    assert await state.get_state()==client.Registration.phone.state
    message.contact.user_id=42
    await client.receive_contact(message,state,None)
    assert await state.get_state()==client.Registration.confirm.state and state.data['phone_source']=='telegram_contact'
    message.chat.id=43
    query=NS(message=message,from_user=NS(id=42),data=f'reg:save:{state.data["reg_key"]}',answer=AsyncMock())
    await client.registration_callback(query,state,None)
    assert query.answer.await_args.kwargs['show_alert'] and await state.get_state()==client.Registration.confirm.state


async def test_profile_edit_starts_with_current_data(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    monkeypatch.setattr(client,'get_user',AsyncMock(return_value=NS(is_active=True,full_name='Старое Имя',phone='79900000000',phone_source='manual')))
    @asynccontextmanager
    async def factory(): yield 'session'
    message=NS(answer=AsyncMock(),edit_text=AsyncMock())
    state=State()
    await client.begin_profile_edit(message,state,factory,42,edit=True)
    assert await state.get_state()==client.Registration.confirm.state and state.data['editing']
    assert state.data['full_name']=='Старое Имя' and state.data['phone']=='79900000000'
    assert 'Изменение профиля' in message.edit_text.await_args.args[0]


async def test_normal_order_final_rechecks_catalog_and_commits_once(monkeypatch):
    bot,factory,message,query=bot_setup(monkeypatch)
    @asynccontextmanager
    async def begin(): yield NS(get=AsyncMock(return_value=NS(name='Новая')))
    class Factory:
        def __call__(self): return factory()
    sessions=Factory(); sessions.begin=begin
    monkeypatch.setattr(bot.consents,'eligible',AsyncMock(return_value=True))
    create=AsyncMock(return_value=NS(id=17,status_code='new'))
    monkeypatch.setattr(bot.requests,'create_request',create)
    state=State(bot.RequestDraft.confirm,{'key':KEY,'service_id':12,'priority':'normal','comment':'Задача','idempotency_key':'b'*32,'catalog_snapshot':('Услуга',Decimal('2500'),'час')})
    query.data=f'req:ok:{KEY}'
    await bot.request_callback(query,state,sessions)
    assert create.call_args.kwargs['expected_catalog']==('Услуга',Decimal('2500'),'час')
    assert create.call_args.kwargs['urgent_call_fee'] is None
    assert state.data=={} and await state.get_state() is None
    await bot.request_callback(query,state,sessions)
    create.assert_awaited_once()
    assert 'оформлена' in message.edit_text.await_args.args[0]
