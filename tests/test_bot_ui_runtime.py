from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import asyncio

import pytest
from PIL import Image
from app.bot import account_screens as account, catalog_screens as cat, wizard_screens as wizard, legal_screens as legal
from app.bot.screens import HOME, Screen, Navigation
from app.bot.ui_config import default_config, update_screen, validate_config
from app.bot.ui_layout import default_composition
from app.bot.ui_registry import REGISTRY
from app.bot.ui_runtime import apply_screen, present, use_config, configured_heading, configured_media
from app.bot.ui_media import update_media
from app.services.bot_ui_runtime import RuntimeUI, dispatch_with_ui
from app.services import bot_ui_versions as versions, bot_ui, notifications
from app.worker.preview import PreviewDelivery
from test_requests import example  # noqa: F401
from test_notification_screens import request, NOW


def actions(screen):
    return sorted(b.action.value for row in screen.rows for b in row)


def labels(screen):
    return [b.text for row in screen.rows for b in row]


def customize(key, composition=None):
    return update_screen(default_config(), key, {f.id:'TEST-'+f.id for f in REGISTRY[key].fields}, composition)


@pytest.mark.parametrize('key', list(REGISTRY))
def test_all_registered_slots_and_payloads(key):
    source = REGISTRY[key].sample
    cfg = customize(key)
    styled = apply_screen(source, cfg)
    assert actions(styled) == actions(source)
    for f in REGISTRY[key].fields:
        if f.kind == 'text':
            assert 'TEST-'+f.id in styled.text
        else:
            assert 'TEST-'+f.id in labels(styled)
    assert apply_screen(source, default_config()) == source


def test_home_reordered_with_notice_and_default():
    cfg = default_config()
    cfg['screens']['home']['text'] = 'Новое меню'
    flat = [b for row in cfg['screens']['home']['rows'] for b in row][::-1]
    cfg['screens']['home']['rows'] = [flat[:3], flat[3:]]
    cfg = validate_config(cfg)
    source = replace(HOME, text='Профиль сохранён.\n\n'+HOME.text)
    styled = apply_screen(source,cfg)
    assert styled.text == 'Профиль сохранён.\n\nНовое меню'
    assert [b.action.value for row in styled.rows for b in row] == [b['action'] for b in flat]
    assert actions(styled) == actions(source)
    cfg['screens']['home']['text']='x'*4096
    assert apply_screen(source,cfg).text==source.text


def test_service_data_is_never_replaced():
    category=NS(id=123,name='💳 Стоимость по каталогу')
    service=NS(id=987,name='📝 Об услуге', price=Decimal('1234'),price_unit=None,
               description='💳 Стоимость по каталогу\n📝 Об услуге\n📞 Что дальше?')
    screen=cat.service_card(service,category,3,2)
    entry=REGISTRY[screen.key]
    layout=[[list(reversed([x for row in group for x in row]))[:3],list(reversed([x for row in group for x in row]))[3:]] for group in default_composition(entry)]
    layout=[[row for row in group if row] for group in layout]
    styled=apply_screen(screen,customize(screen.key,layout))
    assert service.description in styled.text and service.name in styled.text and '1 234 ₽' in styled.text
    assert 'TEST-price_heading' in styled.text
    assert actions(styled)==actions(screen)
    assert [b.action.value for row in styled.rows for b in row] != [b.action.value for row in screen.rows for b in row]


@pytest.mark.parametrize('terminal,history', [(True,True),(False,False),(True,False)])
def test_request_variant_preserves_comment_and_optional_controls(terminal,history):
    r=request(comment='📅 Дата и время\n💳 Стоимость\n📝 Ваш комментарий',service_name_snapshot='📅 Дата и время',catalog_price_snapshot=Decimal('3500'),catalog_price_unit_snapshot=None)
    screen=account.detail_screen(r,'Согласована',2,history,terminal=terminal)
    cfg=customize(screen.key)
    styled=apply_screen(screen,cfg)
    assert styled.text.endswith(r.comment) and r.service_name_snapshot in styled.text
    assert 'TEST-time_heading' in styled.text and '5 000 ₽' in styled.text
    assert 'TEST-refresh' in labels(styled)
    assert ('TEST-repeat' in labels(styled))==terminal
    assert actions(screen)==actions(styled)


def test_too_long_text_falls_back_without_losing_comment():
    sample=REGISTRY['requests.detail'].sample
    # Fill the actual message to the limit without modifying the marked spans.
    screen=replace(sample,text=sample.text+'x'*(4096-len(sample.text.encode('utf-16-le'))//2))
    cfg=update_screen(default_config(),screen.key,{f.id:'x'*min(120,f.limit) for f in REGISTRY[screen.key].fields})
    styled=apply_screen(screen,cfg)
    assert styled.text==screen.text and actions(styled)==actions(screen)


@pytest.mark.parametrize('paid,repeat',[(False,False),(True,False),(True,True),(False,True)])
def test_priority_preserves_payment_and_nonce(paid,repeat):
    screen=wizard.priority_screen('a'*32,Decimal('1700') if paid else None,'Услуга',repeat=repeat,price='3 500 ₽')
    cfg=customize(screen.key)
    styled=apply_screen(screen,cfg)
    assert actions(screen)==actions(styled)
    assert ('1 700 ₽' in styled.text)==paid
    assert ('🔁 Повторный заказ' in styled.text)==repeat
    assert 'TEST-cancel' in labels(styled)
    assert all('a'*32 in a for a in actions(styled))


def test_guest_legal_no_home_injected():
    screen=legal.menu_screen(has_consent=False,registered=False,versions={})
    styled=apply_screen(screen,customize(screen.key,default_composition(REGISTRY[screen.key])))
    assert actions(styled)==actions(screen) and Navigation.HOME.value not in actions(styled)
    assert 'TEST-heading' in styled.text


@asynccontextmanager
async def sessions():
    yield object()


async def test_cache_refresh_restore_and_fail_safe(monkeypatch):
    one=default_config();one['screens']['home']['text']='Первый'
    two=default_config();two['screens']['home']['text']='Второй'
    current=AsyncMock(return_value=0); load=AsyncMock()
    monkeypatch.setattr(versions,'selected_id',current);monkeypatch.setattr(versions,'selected_config',load)
    runtime=RuntimeUI(sessions)
    assert await runtime.load() is None
    load.assert_not_awaited()
    current.return_value=1;load.return_value=(1,one)
    assert await runtime.load()==one and await runtime.load()==one
    assert load.await_count==1
    current.return_value=2;load.return_value=(2,two)
    assert await runtime.load()==two
    current.return_value=3;load.return_value=(3,one)
    assert await runtime.load()==one
    current.side_effect=RuntimeError('do not log private details')
    assert await runtime.load() is None
    current.side_effect=None;current.return_value=4;load.return_value=(4,default_config())
    assert await runtime.load()==default_config()


async def test_concurrent_config_scope_and_reset():
    one=default_config();one['screens']['home']['text']='Первый'
    two=default_config();two['screens']['home']['text']='Второй'
    async def run(cfg):
        with use_config(cfg):
            await asyncio.sleep(0)
            assert present(HOME).text==cfg['screens']['home']['text']
    await asyncio.gather(run(one),run(two))
    assert present(HOME)==HOME
    with pytest.raises(RuntimeError):
        with use_config(one): raise RuntimeError()
    assert present(HOME)==HOME


async def test_preview_middleware_allowlist_and_scope():
    cfg=default_config();cfg['screens']['home']['text']='Тест'
    runtime=NS(load=AsyncMock(return_value=cfg))
    preview=PreviewDelivery(frozenset({123}),100)
    event=NS(message=NS(from_user=NS(id=999)),callback_query=None)
    handler=AsyncMock(side_effect=lambda *_:present(HOME).text)
    assert await dispatch_with_ui(runtime,preview,handler,event,{}) is None
    runtime.load.assert_not_awaited();handler.assert_not_awaited()
    event.message.from_user.id=123
    assert await dispatch_with_ui(runtime,preview,handler,event,{})=='Тест'
    assert present(HOME)==HOME


@pytest.mark.parametrize('key,event,status',[
    ('staff.created','request.created','new'),('staff.reminder','request.reminder','new'),
    ('client.in_progress','request.status_changed','in_progress'),('client.agreed','request.status_changed','agreed'),
    ('client.performing','request.status_changed','performing'),('client.completed','request.status_changed','completed'),
    ('client.rejected','request.status_changed','rejected'),('client.time_changed','request.time_changed','agreed'),
    ('client.price_changed','request.price_changed','agreed')])
async def test_worker_actual_message_uses_published_heading(key,event,status):
    cfg=default_config();cfg['notifications']={key:'Проверка заголовка'}
    r=request(status_code=status,dispatcher_id=None,created_at=NOW)
    state=NS(is_initial=status=='new',is_terminal=status in ('completed','rejected'),name=status)
    n=NS(request_id=r.id,event_type=event,recipient_telegram_id=99,payload={'status_code':status,
        'scheduled_at':r.scheduled_at.isoformat(),'agreed_price':str(r.agreed_price)})
    config=notifications.NotificationSettings()
    from datetime import timedelta
    now=NOW+timedelta(minutes=config.urgent_minutes)
    if event=='request.reminder':n.payload={'slot':0,'first':config.urgent_minutes,'repeat':config.repeat_minutes}
    session=NS(get=AsyncMock(side_effect=[r,state]),scalar=AsyncMock(return_value=1))
    with use_config(cfg):
        text=await notifications.message_for(session,n,config,now)
    assert 'Проверка заголовка' in text and '1 500 ₽' in text and 'ФН-000123' in text
    assert 'PRIVATE' not in text
    assert configured_heading(key) is None


def image_config():
    out=BytesIO();Image.new('RGB',(50,50),'orange').save(out,'PNG')
    return update_media(default_config(),'home',out.getvalue())


def test_media_only_from_scope():
    cfg=image_config()
    assert configured_media('home') is None
    with use_config(cfg):
        assert configured_media('home').startswith(b'\xff\xd8')
        assert configured_media('contact') is None
    assert configured_media('home') is None


@pytest.mark.parametrize('failed',[False,True])
async def test_photo_optional_and_navigation_preserved(failed):
    pytest.importorskip('aiogram')
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendPhoto
    from app.bot.screen_renderer import show_screen
    msg=NS(answer_photo=AsyncMock(),answer=AsyncMock(),edit_text=AsyncMock(),edit_reply_markup=AsyncMock())
    if failed:msg.answer_photo.side_effect=TelegramBadRequest(method=SendPhoto(chat_id=1,photo='x'),message='bad image')
    cfg=image_config();cfg['screens']['home']['text']='Новое оформление'
    with use_config(cfg):
        await show_screen(msg,HOME,edit=True)
    msg.answer_photo.assert_awaited_once()
    if failed:
        assert msg.edit_text.call_args.args[0]=='Новое оформление'
        msg.edit_reply_markup.assert_not_awaited()
    else:
        assert msg.answer_photo.call_args.kwargs['caption']=='Новое оформление'
        msg.answer.assert_not_awaited()
        msg.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
        msg.edit_text.assert_not_awaited()
    keyboard=(msg.edit_text if failed else msg.answer_photo).call_args.kwargs['reply_markup']
    assert sorted(b.callback_data for row in keyboard.inline_keyboard for b in row)==actions(HOME)


async def test_runtime_versions_database(example):
    session,_,_,_,_,employee,_=example
    employee.role='admin';await session.flush()
    @asynccontextmanager
    async def factory():yield session
    runtime=RuntimeUI(factory)
    previous=await versions.selected_id(session)
    draft=await bot_ui.get_draft(session)
    cfg=default_config();cfg['screens']['home']['text']='Опубликованное'
    draft=await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=draft.revision,config=cfg)
    before=await runtime.load()
    first=await versions.select_version(session,actor_id=employee.id,expected_selected=previous,expected_draft=draft.revision,action='publish')
    assert await runtime.load()==cfg
    changed=default_config();changed['screens']['home']['text']='Новый черновик'
    draft=await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=draft.revision,config=changed)
    assert await runtime.load()==cfg
    second=await versions.select_version(session,actor_id=employee.id,expected_selected=first,expected_draft=draft.revision,action='publish')
    assert await runtime.load()==changed
    await versions.select_version(session,actor_id=employee.id,expected_selected=second,expected_draft=draft.revision,action='restore',source_id=first)
    assert await runtime.load()==cfg
