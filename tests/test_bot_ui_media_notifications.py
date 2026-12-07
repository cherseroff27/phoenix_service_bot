from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import base64
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from app.bot import ui_config as ui
from app.bot.ui_media import MEDIA_SLOTS, MAX_UPLOAD, media_bytes, normalize_upload, update_media
from app.bot.ui_notification_config import NOTIFICATIONS, notification_heading, sample_notification, update_notification
from app.services import bot_ui
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_requests import example  # noqa: F401


def image_data(fmt='PNG', size=(64, 32)):
    data = BytesIO()
    Image.new('RGB', size, 'orange').save(data, format=fmt)
    return data.getvalue()


@pytest.mark.parametrize('key', NOTIFICATIONS)
def test_notification_fields_and_protected_content(key):
    cfg = ui.default_config()
    before = {m: sample_notification(cfg, key, m) for m in ('paid', 'urgent', 'normal')}
    new = update_notification(cfg, key, '<b>Новый заголовок</b>')
    for mode, old in before.items():
        result = sample_notification(new, key, mode)
        lines = old.split('\n')
        lines[2] = lines[2].replace(notification_heading(cfg, key), '<b>Новый заголовок</b>', 1)
        assert result == '\n'.join(lines)
        assert 'ФН-000125' in result and 'Генеральная уборка' in result
        assert ('+1 500 ₽' in result) == (mode == 'paid')
    assert 'notifications' not in cfg


@pytest.mark.parametrize('value', ['', '  ', 'a\nb', '😀'*61, None, '\x00'])
def test_notification_invalid(value):
    with pytest.raises(ui.UIConfigError): update_notification(ui.default_config(), 'staff.created', value)


@pytest.mark.parametrize('fmt', ['PNG', 'JPEG', 'WEBP'])
def test_raster_normalization(fmt):
    raw = image_data(fmt, (1500, 1000))
    stored = normalize_upload(raw)
    with Image.open(BytesIO(media_bytes(stored))) as image:
        assert image.format == 'JPEG' and image.mode == 'RGB' and max(image.size) == 1280
        assert not image.getexif() and not image.info.get('icc_profile')


@pytest.mark.parametrize('raw', [b'', b'<svg onload="alert(1)"/>', b'GIF89a', b'x'*(MAX_UPLOAD+1), b'\xff\xd8\xff'])
def test_invalid_upload(raw):
    with pytest.raises(ui.UIConfigError): normalize_upload(raw)


def test_reject_animated_and_oversized():
    data = BytesIO(); a = Image.new('RGB',(8,8),'red'); b=Image.new('RGB',(8,8),'blue')
    a.save(data,format='PNG',save_all=True,append_images=[b],duration=100)
    with pytest.raises(ui.UIConfigError): normalize_upload(data.getvalue())
    with pytest.raises(ui.UIConfigError): normalize_upload(image_data(size=(2001,2000)))


@pytest.mark.parametrize('key', MEDIA_SLOTS)
def test_media_roundtrip_and_other_settings(key):
    cfg = update_notification(ui.default_config(), 'staff.created','Заявка поступила')
    new = update_media(cfg,key,image_data())
    assert ui.validate_config(new) == new
    assert ui.home_from_config(new) == ui.home_from_config(cfg)
    assert notification_heading(new,'staff.created') == 'Заявка поступила'
    labels = {b.action.value:b.text for row in ui.home_from_config(new).rows for b in row}
    revised = ui.update_home(new,'Новое меню',labels,'single')
    assert revised['media'] == new['media'] and revised['notifications']==cfg['notifications']
    assert 'media' not in update_media(new,key)


@pytest.mark.parametrize('mutation',['key','digest','base64','url','format','notifications'])
def test_invalid_config_media(mutation):
    cfg = update_media(ui.default_config(),'home',image_data())
    item = cfg['media']['home']
    if mutation == 'key': cfg['media']['legal.menu'] = item
    elif mutation == 'digest': item['sha256'] = '0'*64
    elif mutation == 'base64': item['data'] = '!!'
    elif mutation == 'url': item['url'] = 'https://example.com/image'
    elif mutation == 'format':
        data=image_data(); item.update(data=base64.b64encode(data).decode(),sha256=sha256(data).hexdigest())
    else: cfg['notifications']={'request.fake':'x'}
    with pytest.raises(ui.UIConfigError): ui.validate_config(cfg)


def test_routes(web, monkeypatch):
    client, employee, _ = web
    state=bot_ui.Draft(0,ui.default_config())
    async def read(session): return state
    async def save(session, *, actor_id, expected_revision, config):
        nonlocal state
        assert actor_id==employee.id
        if expected_revision != state.revision: raise ui.UIConfigError('Черновик уже изменён.')
        state=bot_ui.Draft(state.revision+1,ui.validate_config(config)); return state
    monkeypatch.setattr(bot_ui,'get_draft',read); monkeypatch.setattr(bot_ui,'save_draft',save)
    assert client.get('/bot-ui/media').status_code==303
    sign_in(client)
    assert client.get('/bot-ui/media').status_code==403
    assert client.get('/bot-ui/media/home/0').status_code==403
    assert client.get('/bot-ui/notifications').status_code==403
    employee.role='admin'
    page=client.get('/bot-ui/notifications'); token=csrf(page)
    assert page.status_code==200 and all(k in page.text for k in NOTIFICATIONS)
    notice={'csrf':token,'revision':0,'key':'staff.created','heading':'<script>Example</script>'}
    assert client.post('/bot-ui/notifications',data={**notice,'csrf':'bad'}).status_code==403
    assert client.post('/bot-ui/notifications',data={**notice,'event':'fake'}).status_code==400
    assert client.post('/bot-ui/notifications',data=notice).status_code==303
    assert '<script>Example</script>' not in client.get('/bot-ui/notifications').text
    assert client.post('/bot-ui/notifications',data=notice).status_code==400
    form={'csrf':token,'revision':1,'action':'upload'}
    url='/bot-ui/media/home'
    assert client.post(url,data={**form,'csrf':'bad'},files={'image':('test.png',image_data(),'image/png')}).status_code==403
    assert client.post(url,data=form,files={'image':('test.svg',b'<svg/>','image/svg+xml')}).status_code==400
    assert client.post(url,data=form,files={'image':('test.png',image_data(),'image/png')}).status_code==303
    response=client.get('/bot-ui/media/home/2')
    assert response.status_code==200 and response.headers['content-type']=='image/jpeg'
    assert response.headers['cache-control']=='no-store' and response.content==media_bytes(state.config['media']['home'])
    assert client.get('/bot-ui/media/home/1').status_code==404
    assert '/bot-ui/media/home/2' in client.get('/bot-ui').text
    assert 'data-media-keys' in client.get('/bot-ui/simulator').text
    assert client.post(url,data=form,files={'image':('test.png',image_data(),'image/png')}).status_code==400
    assert client.post(url,data={'csrf':token,'revision':2,'action':'remove'}).status_code==303
    assert client.get('/bot-ui/media/home/3').status_code==404
    assert state.revision==3 and 'media' not in state.config
    assert state.config['notifications']['staff.created']=='<script>Example</script>'


async def test_media_notifications_database(example):
    session,_,_,_,_,employee,_=example
    employee.role='admin'; await session.flush()
    before=await bot_ui.get_draft(session)
    config=update_media(update_notification(before.config,'client.price_changed','Новая стоимость'),'home',image_data())
    saved=await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=before.revision,config=config)
    assert saved==await bot_ui.get_draft(session)
    assert media_bytes(saved.config['media']['home'])
    assert notification_heading(saved.config,'client.price_changed')=='Новая стоимость'
