from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.bot.catalog_screens import units
from app.bot.notification_screens import staff_message, client_message
from app.database.models import Notification
from app.services import notifications as notices, dispatch_actions, urgent_call, requests
from app.worker.preview import AFTER_ENV, RECIPIENTS_ENV, parse_recipients, preview_policy, PreviewDelivery
from test_requests import example  # noqa: F401
from uuid import uuid4

NOW = datetime(2026, 12, 7, 10, tzinfo=timezone.utc)


def request(**kwargs):
    values = dict(id=123, service_name_snapshot='Сборка мебели', client_name_snapshot='Клиент',
        client_phone_snapshot='79900000000', comment='Тест', internal_comment='PRIVATE',
        created_at=NOW, scheduled_at=NOW, agreed_price=Decimal('5000'), priority='urgent',
        urgent_call_fee=Decimal('1500'), status_code='agreed', rejection_reason=None, client_id=1)
    values.update(kwargs)
    return NS(**values)


@pytest.mark.parametrize('status,title', [
    ('in_progress','принята в работу'), ('agreed','согласована'), ('performing','выполняются'),
    ('completed','завершены'), ('rejected','отклонена'), ('unknown','Изменён статус')])
def test_client_titles(status,title):
    text = client_message(request(status_code=status), 'Тестовый статус', 'request.status_changed')
    assert title in text and 'ФН-000123' in text and '5 000 ₽' in text
    assert '+1 500 ₽' in text and '13:00' in text
    assert 'PRIVATE' not in text and '79900000000' not in text


@pytest.mark.parametrize('priority,fee,paid', [('normal',None,False),('urgent',None,False),('urgent',Decimal('1500'),True)])
def test_staff_priority(priority,fee,paid):
    r = request(priority=priority,urgent_call_fee=fee)
    for reminder in (False,True):
        text = staff_message(r,reminder)
        assert ('Внеочередной вызов: +1 500 ₽' in text) == paid
        assert ('без доплаты' in text) == (priority=='urgent' and not paid)
        assert 'PRIVATE' not in text and '79900000000' in text
        assert ('ожидает обработки' in text) == reminder


def test_long_staff_comment_with_unicode():
    r = request(comment='😀'*2000,client_name_snapshot='😀'*200,service_name_snapshot='😀'*200)
    text = staff_message(r)
    assert 0 < units(text) <= 4096 and 'Полный комментарий' in text
    assert '+1 500 ₽' in text and '79900000000' in text
    assert 'Откройте заявку' in text
    text.encode('utf-8')


def test_client_rejection_is_not_truncated():
    r = request(status_code='rejected', rejection_reason='😀'*1000,
                service_name_snapshot='😀'*200)
    text = client_message(r,'Отказ','request.status_changed')
    assert r.rejection_reason in text and units(text)<=4096


@pytest.mark.parametrize('raw',['','-1','0','01','1,1','1,','1;2','abc',str(2**63)])
def test_invalid_preview_recipients(raw):
    with pytest.raises(ValueError): parse_recipients(raw)


def settings(**kwargs):
    values = dict(app_env='development',postgres_db='phoenix_rehearsal_'+'a'*32,
                  postgres_host='127.0.0.1',postgres_port=5433)
    values.update(kwargs)
    return NS(**values)


def test_preview_delivery_policy():
    env = {RECIPIENTS_ENV:'12, 34',AFTER_ENV:'100'}
    assert preview_policy(settings(),env)==PreviewDelivery(frozenset({12,34}),100)
    assert preview_policy(settings(postgres_db='phoenix_service_db'),{}) is None
    assert preview_policy(settings(app_env='production',postgres_db='phoenix_service_db'),{}) is None


@pytest.mark.parametrize('override,env', [({},{}),({}, {RECIPIENTS_ENV:'12'}),
    ({},{RECIPIENTS_ENV:'12',AFTER_ENV:'-1'}),
    ({'postgres_db':'phoenix_service_db'}, {RECIPIENTS_ENV:'12',AFTER_ENV:'0'}),
    ({'app_env':'production'}, {RECIPIENTS_ENV:'12',AFTER_ENV:'0'}),
    ({'postgres_host':'remote'}, {RECIPIENTS_ENV:'12',AFTER_ENV:'0'}),
    ({'postgres_port':5432}, {RECIPIENTS_ENV:'12',AFTER_ENV:'0'})])
def test_preview_delivery_refuses_unsafe(override,env):
    with pytest.raises(RuntimeError): preview_policy(settings(**override),env)


async def test_preview_claim_filters():
    session = NS(scalar=AsyncMock(return_value=None))
    policy = PreviewDelivery(frozenset({12,34}),100)
    assert await notices.reserve_one(session,notices.NotificationSettings(_env_file=None),NOW,preview=policy) is None
    sql = str(session.scalar.call_args.args[0].compile(compile_kwargs={'literal_binds':True}))
    assert 'notifications.request_id > 100' in sql
    assert 'notifications.recipient_telegram_id IN (' in sql
    assert '12' in sql and '34' in sql


@pytest.mark.parametrize('price,payload,terminal,allowed', [
    (Decimal('5000.00'),{'agreed_price':'5000'},False,True),
    (None,{'agreed_price':None},False,True),
    (Decimal('5000'),{'agreed_price':'4000'},False,False),
    (None,{},False,False),
    (Decimal('5000'),{'agreed_price':'NaN'},False,False),
    (Decimal('5000'),{'agreed_price':'5000'},True,False)])
async def test_price_message_revalidation(price,payload,terminal,allowed):
    r=request(agreed_price=price)
    session=NS(get=AsyncMock(side_effect=[r,NS(name='Согласована',is_terminal=terminal)]),scalar=AsyncMock(return_value=1))
    n=NS(request_id=r.id,recipient_telegram_id=12,event_type='request.price_changed',payload={'status_code':r.status_code,**payload})
    result=await notices.message_for(session,n,notices.NotificationSettings(_env_file=None),NOW)
    assert (result is not None)==allowed
    if result: assert 'Изменена согласованная стоимость' in result


async def test_paid_notification_and_price_database(example):
    session,user,_,_,service,actor,_=example
    actor.role='admin'
    await session.flush()
    config=await urgent_call.get_settings(session)
    await urgent_call.save_settings(session,actor_id=actor.id,expected_revision=config.revision if config else 0,raw_fee='1500')
    r=await requests.create_request(session,telegram_id=user.telegram_id,service_id=service.id,
        priority='urgent',comment='Проверка',idempotency_key=uuid4(),urgent_call_fee=Decimal('1500'))
    cfg=notices.NotificationSettings(_env_file=None)
    created=await session.scalar(select(Notification).where(Notification.request_id==r.id,
        Notification.event_type=='request.created',Notification.recipient_telegram_id==actor.telegram_id))
    assert created is not None
    assert '+1 500 ₽' in await notices.message_for(session,created,cfg,NOW)
    async def action(kind,**kwargs):
        await dispatch_actions.apply_action(session,request_id=r.id,actor_id=actor.id,
            expected_version=r.version,action=kind,**kwargs)
    await action('take')
    assert await notices.message_for(session,created,cfg,NOW) is None
    for price in ('4000','5000','5000'):
        await action('save',address='Тестовый адрес',agreed_price=price)
    rows=(await session.scalars(select(Notification).where(Notification.request_id==r.id,
        Notification.event_type=='request.price_changed').order_by(Notification.id))).all()
    assert len(rows)==2
    assert await notices.message_for(session,rows[0],cfg,NOW) is None
    text=await notices.message_for(session,rows[1],cfg,NOW)
    assert '5 000 ₽' in text and '+1 500 ₽' in text
    await action('save',address='Тестовый адрес',agreed_price='6000',scheduled_at='2026-12-08T12:00')
    time_event=await session.scalar(select(Notification).where(Notification.request_id==r.id,
        Notification.event_type=='request.time_changed'))
    assert '6 000 ₽' in await notices.message_for(session,time_event,cfg,NOW)
    assert await notices.message_for(session,rows[1],cfg,NOW) is None
