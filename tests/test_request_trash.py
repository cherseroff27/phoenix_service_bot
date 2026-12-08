from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.database.models import Appointment, Notification, PurgedRequest, RequestArchiveEvent, RequestStatusHistory, ServiceRequest
from app.services import dispatch, dispatch_actions, notifications, request_archive, requests, request_trash
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_requests import example, make_request  # noqa: F401


def test_eligible_only_new_test_or_terminal():
    r = SimpleNamespace(dispatcher_id=None)
    initial = SimpleNamespace(is_initial=True, is_terminal=False)
    ongoing = SimpleNamespace(is_initial=False, is_terminal=False)
    terminal = SimpleNamespace(is_initial=False, is_terminal=True)
    assert request_trash.eligible(r, initial, test=True)
    assert not request_trash.eligible(r, initial, test=False)
    assert not request_trash.eligible(r, ongoing, test=True)
    r.dispatcher_id = 1
    assert not request_trash.eligible(r, initial, test=True)
    assert request_trash.eligible(r, terminal, test=False)
    assert not request_trash.eligible(r, None, test=True)


async def test_explicit_confirmation_and_selection():
    for selection, action, confirm in [(['1:1'], 'trash_test', ''), (['1:1'], 'purge', 'ТЕСТ'),
                                       (['1:1','1:1'], 'trash', ''), ([], 'restore', '')]:
        with pytest.raises(dispatch_actions.DispatchError):
            await request_trash.change(None, actor_id=1, selection=selection, action=action, confirm=confirm)


def test_staff_and_client_query_predicates():
    dialect = postgresql.dialect()
    assert 'requests.trashed_at IS NULL' in str(dispatch.request_query().compile(dialect=dialect))
    assert 'requests.purge_after IS NULL' in str(requests.own_requests(1).compile(dialect=dialect))


def test_web_admin_only_and_csrf(web, monkeypatch):
    client, employee, _ = web
    action = AsyncMock(return_value=1)
    monkeypatch.setattr(request_trash, 'change', action)
    assert client.get('/requests/trash').status_code == 303
    sign_in(client)
    page = client.get('/requests')
    assert '/requests/trash' not in page.text
    assert client.get('/requests/trash').status_code == 403
    assert client.post('/requests/trash-bulk', data={'csrf':csrf(page),'action':'trash','trash_selected':'42:1'}).status_code == 403
    client.post('/logout', data={'csrf':csrf(page)})
    employee.role='admin'
    sign_in(client)
    page = client.get('/requests')
    assert 'href="/requests/trash"' in page.text and 'form="trash-form"' in page.text
    assert 'name="trash_selected" value="42:1"' in page.text
    assert 'action="/requests/trash-bulk"' in client.get('/requests/42').text
    assert client.post('/requests/trash-bulk', data={'csrf':'invalid','action':'trash','trash_selected':'42:1'}).status_code == 403
    action.assert_not_awaited()
    response = client.post('/requests/trash-bulk',data={'csrf':csrf(page),'action':'trash_test','confirm':'ТЕСТ','trash_selected':'42:1'})
    assert response.status_code == 303 and response.headers['location']=='/requests/trash'
    assert action.call_args.kwargs == {'actor_id':1,'selection':['42:1'],'action':'trash_test','confirm':'ТЕСТ'}


def test_trash_listing_and_restore(web, monkeypatch):
    client, employee, _ = web
    employee.role = 'admin'
    sign_in(client)
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(id=42, version=3, service_name_snapshot='Тест', client_name_snapshot='<img>',
                          trashed_at=now, purge_after=now+timedelta(days=30))
    other = SimpleNamespace(id=43, version=2, service_name_snapshot='Работа', client_name_snapshot='Клиент',
                          trashed_at=now, purge_after=None)
    monkeypatch.setattr(request_trash,'listing',AsyncMock(return_value=([(row,'Новая'),(other,'Завершена')],2,1,1)))
    action=AsyncMock(return_value=2)
    monkeypatch.setattr(request_trash,'change',action)
    page=client.get('/requests/trash')
    assert page.status_code==200 and '30 дн.' in page.text and 'Без автоудаления' in page.text
    assert '&lt;img&gt;' in page.text and 'value="42:3"' in page.text and 'value="43:2"' in page.text
    response=client.post('/requests/trash-bulk',data={'csrf':csrf(page),'action':'restore','source':'trash','trash_selected':['42:3','43:2']})
    assert response.status_code==303 and response.headers['location']=='/requests/trash'
    assert action.call_args.kwargs['selection']==['42:3','43:2']


def test_stale_batch_error_returns_list(web, monkeypatch):
    client, employee, _=web
    employee.role='admin'
    sign_in(client)
    monkeypatch.setattr(request_trash,'change',AsyncMock(side_effect=dispatch_actions.DispatchError('Обновите список.',409)))
    page=client.get('/requests')
    response=client.post('/requests/trash-bulk',data={'csrf':csrf(page),'action':'trash','trash_selected':'42:1','source':'archive'})
    assert response.status_code==409 and 'Обновите список.' in response.text and 'Архив заявок' in response.text


async def test_notification_material_for_trashed_test():
    session=SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(purge_after=datetime.now(timezone.utc))))
    assert await notifications.message_for(session,SimpleNamespace(request_id=1),None,datetime.now(timezone.utc)) is None


async def test_database_test_trash_restore_and_purge(example):
    session,user,_,_,service,employee,_=example
    employee.role='admin'
    await session.flush()
    key=uuid4()
    r=await make_request(session,user,service,key)
    rid=r.id
    now=datetime.now(timezone.utc)
    async def change(action, version=None, confirm=''):
        return await request_trash.change(session,actor_id=employee.id,selection=[f'{rid}:{version or r.version}'],action=action,confirm=confirm,now=now)
    await change('trash_test',confirm='ТЕСТ')
    assert r.purge_after==now+timedelta(days=30)
    assert (await dispatch.list_dispatch_requests(session,search=f'ФН-{rid}'))[1]==0
    assert await requests.get_request(session,user.telegram_id,rid) is None
    assert (await request_trash.listing(session))[1]>=1
    with pytest.raises(requests.RequestError):
        await make_request(session,user,service,key)
    with pytest.raises(dispatch_actions.DispatchError):
        await dispatch_actions.apply_action(session,request_id=rid,actor_id=employee.id,expected_version=r.version,action='take')
    assert await request_trash.purge_due(session,now+timedelta(days=29),after_request_id=rid-1)==0
    await change('restore')
    assert r.trashed_at is None and r.purge_after is None
    assert await requests.get_request(session,user.telegram_id,rid)
    await change('trash_test',confirm='ТЕСТ')
    assert await request_trash.purge_due(session,now+timedelta(days=31),after_request_id=rid)==0
    assert await request_trash.purge_due(session,now+timedelta(days=31),after_request_id=rid-1)==1
    assert await session.get(ServiceRequest,rid) is None
    assert await session.get(PurgedRequest,rid) is not None
    for model in (Notification,RequestStatusHistory,Appointment,RequestArchiveEvent):
        assert await session.scalar(select(model.id).where(model.request_id==rid)) is None
    with pytest.raises(requests.RequestError):
        await make_request(session,user,service,key)


async def test_database_real_archive_and_trash(example):
    session,user,_,_,service,employee,_=example
    employee.role='admin'
    await session.flush()
    r=await make_request(session,user,service)
    await dispatch_actions.apply_action(session,request_id=r.id,actor_id=employee.id,expected_version=r.version,action='take')
    await dispatch_actions.apply_action(session,request_id=r.id,actor_id=employee.id,expected_version=r.version,action='transition',target_status='rejected',rejection_reason='Отказ')
    await request_archive.change(session,request_id=r.id,actor_id=employee.id,expected_event=0,action='archive')
    now=datetime.now(timezone.utc)
    await request_trash.change(session,actor_id=employee.id,selection=[f'{r.id}:{r.version}'],action='trash',now=now)
    assert r.trashed_at is not None and r.purge_after is None
    assert (await dispatch.list_dispatch_requests(session,search=f'ФН-{r.id}',archived=True))[1]==0
    assert await requests.get_request(session,user.telegram_id,r.id)
    assert await request_trash.purge_due(session,now+timedelta(days=1000),after_request_id=r.id-1)==0
    await request_trash.change(session,actor_id=employee.id,selection=[f'{r.id}:{r.version}'],action='restore')
    assert (await dispatch.list_dispatch_requests(session,search=f'ФН-{r.id}',archived=True))[1]==1


async def test_database_batch_is_atomic_and_dispatcher_denied(example):
    session,user,_,_,service,employee,_=example
    a=await make_request(session,user,service)
    b=await make_request(session,user,service)
    selection=[f'{a.id}:{a.version}',f'{b.id}:{b.version+1}']
    with pytest.raises(dispatch_actions.DispatchError) as err:
        await request_trash.change(session,actor_id=employee.id,selection=selection,action='trash_test',confirm='ТЕСТ')
    assert err.value.status_code==403
    employee.role='admin'
    await session.flush()
    a_id,b_id=a.id,b.id
    with pytest.raises(dispatch_actions.DispatchError) as err:
        await request_trash.change(session,actor_id=employee.id,selection=selection,action='trash_test',confirm='ТЕСТ')
    assert err.value.status_code==409
    for rid in (a_id,b_id):
        r=await session.get(ServiceRequest,rid,populate_existing=True)
        assert r.trashed_at is None


async def test_database_processing_and_active_work_protected(example):
    session,user,_,_,service,employee,_=example
    employee.role='admin'
    await session.flush()
    r=await make_request(session,user,service)
    rid=r.id
    n=await session.scalar(select(Notification).where(Notification.request_id==rid).limit(1))
    n.state='processing'
    n.locked_at=datetime.now(timezone.utc)
    await session.flush()
    with pytest.raises(dispatch_actions.DispatchError):
        await request_trash.change(session,actor_id=employee.id,selection=[f'{rid}:{r.version}'],action='trash_test',confirm='ТЕСТ')
    r=await session.get(ServiceRequest,rid,populate_existing=True)
    assert r.trashed_at is None
    await dispatch_actions.apply_action(session,request_id=rid,actor_id=employee.id,expected_version=r.version,action='take')
    with pytest.raises(dispatch_actions.DispatchError):
        await request_trash.change(session,actor_id=employee.id,selection=[f'{rid}:{r.version}'],action='trash_test',confirm='ТЕСТ')


async def test_database_test_notifications_pause_and_restore(example):
    session,user,_,_,service,employee,_=example
    employee.role='admin'
    await session.flush()
    r=await make_request(session,user,service)
    now=datetime.now(timezone.utc)+timedelta(seconds=5)
    preview=SimpleNamespace(after_request_id=r.id-1,recipients={employee.telegram_id})
    await request_trash.change(session,actor_id=employee.id,selection=[f'{r.id}:{r.version}'],action='trash_test',confirm='ТЕСТ')
    cfg=notifications.NotificationSettings(_env_file=None)
    assert await notifications.reserve_one(session,cfg,now,preview=preview) is None
    await request_trash.change(session,actor_id=employee.id,selection=[f'{r.id}:{r.version}'],action='restore')
    claim=await notifications.reserve_one(session,cfg,now,preview=preview)
    assert claim and claim.recipient==employee.telegram_id


async def test_database_price_protects_against_auto_purge(example):
    from decimal import Decimal
    session,user,_,_,service,employee,_=example
    employee.role='admin'
    await session.flush()
    r=await make_request(session,user,service)
    await dispatch_actions.apply_action(session,request_id=r.id,actor_id=employee.id,expected_version=r.version,action='take')
    await dispatch_actions.apply_action(session,request_id=r.id,actor_id=employee.id,expected_version=r.version,action='transition',target_status='rejected',rejection_reason='Тест',agreed_price='100')
    rid=r.id
    assert r.agreed_price==Decimal('100')
    with pytest.raises(dispatch_actions.DispatchError) as err:
        await request_trash.change(session,actor_id=employee.id,selection=[f'{r.id}:{r.version}'],action='trash_test',confirm='ТЕСТ')
    assert err.value.status_code==409
    r=await session.get(ServiceRequest,rid,populate_existing=True)
    assert r.trashed_at is None
    await request_trash.change(session,actor_id=employee.id,selection=[f'{r.id}:{r.version}'],action='trash')
    assert r.purge_after is None
