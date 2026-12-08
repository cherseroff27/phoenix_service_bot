from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from app.bot import wizard_screens as wizard, ui_config
from app.bot.ui_simulator import build_simulation
from app.bot.ui_registry import REGISTRY, defaults
from app.bot.ui_layout import default_composition
from app.bot.ui_runtime import apply_screen
from app.services import request_materials as media, requests, dispatch
from app.database.models import ServiceRequest
from test_requests import example  # noqa: F401
from test_dispatch_web import web, sign_in  # noqa: F401
from test_repeat_order import State, bot_setup


def material(i=1, kind='photo', size=1000):
    return dict(kind=kind, file_id=f'opaque_file_{i}', unique_id=f'unique_{i}', size=size)


@pytest.mark.parametrize('bad',[None, {}, [material(i) for i in range(6)], [material(),material()],
    [material(size=0)], [material(size=True)], [material(size=media.MAX_FILE_BYTES+1)],
    [material(i,size=media.MAX_FILE_BYTES) for i in range(3)], [material(kind='document')],
    [{**material(),'url':'https://example.org'}], [{**material(),'file_id':'https://example.org'}]])
def test_invalid_materials(bad):
    with pytest.raises(media.MaterialError):
        media.validate_materials(bad)


def test_valid_media_copy_and_public_fields():
    items=[material(),material(2,'video',media.MAX_FILE_BYTES)]
    validated=media.validate_materials(items)
    assert validated==items and validated is not items and validated[0] is not items[0]
    assert media.public_items(items)==[dict(index=1,kind='photo',size=1000),dict(index=2,kind='video',size=media.MAX_FILE_BYTES)]


def test_message_photo_video_and_unsupported():
    def file(i,size=100):
        return NS(file_id=f'file_{i}',file_unique_id=f'unique_{i}',file_size=size,mime_type='video/mp4')
    assert media.from_message(NS(photo=[file(1),file(2)],video=None))['file_id']=='file_2'
    assert media.from_message(NS(photo=None,video=file(3)))['kind']=='video'
    with pytest.raises(media.MaterialError):
        media.from_message(NS(photo=None,video=None))
    with pytest.raises(media.MaterialError):
        media.from_message(NS(photo=None,video=NS(mime_type='video/webm')))


def test_content_and_bounded_download(monkeypatch):
    jpeg=b'\xff\xd8\xffimage\xff\xd9'
    mp4=b'\x00\x00\x00\x10ftypmp42\x00\x00\x00\x00'
    assert media.verify_content('photo',jpeg)==('image/jpeg','photo.jpg')
    assert media.verify_content('video',mp4)==('video/mp4','video.mp4')
    with pytest.raises(media.MaterialError): media.verify_content('photo',b'<html>')
    with pytest.raises(media.MaterialError): media.verify_content('video',b'<html>')
    monkeypatch.setattr(media,'MAX_FILE_BYTES',4)
    with media.BoundedBuffer() as buf:
        buf.write(b'1234')
        with pytest.raises(media.MaterialError): buf.write(b'5')


def test_existing_config_and_protected_attachment_control():
    entry=REGISTRY['order.confirm']; cfg=ui_config.update_screen(ui_config.default_config(),entry.key,defaults(entry),default_composition(entry))
    screen=wizard.confirmation_screen('a'*32,NS(name='Тест',price=None,price_unit=None),dict(priority='normal',materials=[material()]),'описание')
    styled=apply_screen(screen,cfg)
    assert any(b.text=='📎 Фото и видео (1/5)' and b.action.value=='req:materials:'+'a'*32 for r in styled.rows for b in r)
    assert set(b.action.value for r in styled.rows for b in r)==set(b.action.value for r in screen.rows for b in r)
    assert 'opaque_file' not in wizard.materials_screen('a'*32,[material()]).text


def test_simulator_optional_materials():
    graph=build_simulation(ui_config.default_config())['nodes']
    node=graph['order.new.confirm.normal']
    assert any(b['next']=='order.new.materials.normal' for r in node['rows'] for b in r)
    assert 'фото: 1' in graph['order.new.materials.normal.sample']['text']
    assert any('1/5' in b['text'] for r in graph['order.new.confirm.normal.sample']['rows'] for b in r)


def test_web_material_access_and_no_raw_reference(web,monkeypatch):
    client,employee,_=web
    path='/requests/42/materials/1'
    assert client.get(path).status_code==403
    sign_in(client)
    original=dispatch.request_detail
    async def detail(session,request_id):
        row,history=await original(session,request_id)
        if row: row[0].materials=[material()]
        return row,history
    monkeypatch.setattr(dispatch,'request_detail',detail)
    download=AsyncMock(return_value=(b'\xff\xd8\xffimage\xff\xd9','image/jpeg','photo.jpg'))
    monkeypatch.setattr(media,'download',download)
    page=client.get('/requests/42')
    assert path in page.text and 'opaque_file' not in page.text and 'unique_1' not in page.text
    result=client.get(path)
    assert result.status_code==200 and result.headers['content-type']=='image/jpeg'
    assert result.headers['cache-control']=='no-store' and result.headers['x-content-type-options']=='nosniff'
    download.assert_awaited_once_with(material())
    assert client.get('/requests/42/materials/2').status_code==404
    assert client.get('/requests/43/materials/1').status_code==404
    assert client.get('/requests/42/materials/0').status_code==404
    download.side_effect=RuntimeError('secret token')
    result=client.get(path)
    assert result.status_code==502 and 'secret token' not in result.text
    employee.is_active=False
    assert client.get(path).status_code==403


async def test_material_draft_and_stale_callbacks(monkeypatch):
    bot,factory,message,query=bot_setup(monkeypatch)
    monkeypatch.setattr(bot.legal_flow,'require',AsyncMock(return_value=True))
    state=State(bot.RequestDraft.confirm,{'key':'a'*32,'priority':'normal','comment':'Задача','service_id':12})
    query.data='req:materials:'+'a'*32
    await bot.request_callback(query,state,factory)
    assert await state.get_state()==bot.RequestDraft.materials.state
    message.photo=[NS(file_id='file_1',file_unique_id='unique_1',file_size=100)]
    message.video=None
    old=state.data['key']
    await bot.receive_material(message,state,factory)
    assert len(state.data['materials'])==1 and state.data['key']!=old
    query.data='req:materials_clear:'+old
    await bot.request_callback(query,state,factory)
    assert len(state.data['materials'])==1
    query.data='req:materials_remove:'+state.data['key']
    await bot.request_callback(query,state,factory)
    assert state.data['materials']==[]
    query.data='req:cancel:'+state.data['key']
    await bot.request_callback(query,state,factory)
    assert not state.data and await state.get_state() is None


async def test_materials_persist_and_idempotent(example):
    session,user,other,_,service,_,_=example
    key=uuid4(); items=[material(),material(2,'video')]
    async def create(who, key, values):
        return await requests.create_request(session,telegram_id=who.telegram_id,service_id=service.id,priority='normal',comment='Тест',idempotency_key=key,materials=values)
    first=await create(user,key,items)
    assert first.materials==items
    retry=await create(user,key,[material(3)])
    assert retry.id==first.id and retry.materials==items
    assert (await create(user,uuid4(),[])).materials==[]
    assert await requests.get_request(session,other.telegram_id,first.id) is None
    session.expire(first,['materials'])
    await session.refresh(first,['materials'])
    assert first.materials==items


def test_staff_and_client_see_count_not_references():
    from app.bot.notification_screens import staff_message
    from app.bot.account_screens import detail_screen
    from test_notification_screens import request
    row=request(materials=[material(),material(2,'video')],catalog_price_snapshot=None,catalog_price_unit_snapshot=None)
    staff=staff_message(row)
    client=detail_screen(row,'Новая',0,False,terminal=False).text
    for result in (staff,client):
        assert 'Сопроводительные материалы: 2' in result and 'opaque_file' not in result
