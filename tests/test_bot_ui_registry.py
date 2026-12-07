from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.bot import ui_config as ui
from app.bot.ui_registry import REGISTRY, defaults, preview
from app.bot.screens import HOME
from app.services import bot_ui
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_requests import example  # noqa: F401


@pytest.mark.parametrize('key', tuple(REGISTRY))
def test_registry_default_and_changed_preview(key):
    entry = REGISTRY[key]
    assert entry.key == entry.sample.key
    assert preview(entry, defaults(entry)) == entry.sample
    assert len({f.id for f in entry.fields}) == len(entry.fields)
    for field in entry.fields:
        # A slot must point to one known sample element, not user data or a callback.
        occurrences = (sum(b.text == field.default for row in entry.sample.rows for b in row)
                       if field.kind == 'button' else entry.sample.text.splitlines().count(field.default))
        assert occurrences == 1
    values = {f.id: 'Пример '+f.id for f in entry.fields}
    config = ui.update_screen(ui.default_config(), key, values)
    screen = preview(entry, ui.screen_values(config, key))
    assert screen != entry.sample
    assert [[b.action for b in row] for row in screen.rows] == [[b.action for b in row] for row in entry.sample.rows]
    for field in entry.fields:
        assert (values[field.id] in [b.text for row in screen.rows for b in row] if field.kind == 'button' else values[field.id] in screen.text.splitlines())
    assert ui.home_from_config(config) == HOME


def test_old_home_only_config_and_multiple_screen_saves():
    original = ui.default_config()
    assert ui.validate_config(original) == original
    a = ui.screen_values(original,'catalog.root'); a['heading'] = 'Мой каталог'
    b = ui.screen_values(original,'profile'); b['heading'] = 'Мой кабинет'
    first = ui.update_screen(original,'catalog.root',a)
    second = ui.update_screen(first,'profile',b)
    labels = {button.action.value:button.text for row in HOME.rows for button in row}
    third = ui.update_home(second,'Новый текст',labels,'double')
    assert ui.screen_values(third,'catalog.root') == a
    assert ui.screen_values(third,'profile') == b
    assert ui.home_from_config(third).text == 'Новый текст'
    assert original == ui.default_config()
    a['heading']='changed after save'
    assert ui.screen_values(third,'catalog.root')['heading']=='Мой каталог'


@pytest.mark.parametrize('change',['extra','missing','blank','long','control','surrogate','wrong_type','unknown_screen','unknown_structure'])
def test_reject_bad_fields(change):
    key='catalog.service'; config=ui.update_screen(ui.default_config(),key,defaults(REGISTRY[key]))
    fields=config['screens'][key]['fields']
    if change=='extra': fields['callback']='req:new:5'
    elif change=='missing': del fields['order']
    elif change=='blank': fields['order']=' '
    elif change=='long': fields['order']='😀'*33
    elif change=='control': fields['price_heading']='x\ny'
    elif change=='surrogate': fields['order']='\ud800'
    elif change=='wrong_type': fields['order']=None
    elif change=='unknown_screen': config['screens']['unexpected']={'fields':fields}
    elif change=='unknown_structure': config['screens'][key]['rows']=[]
    with pytest.raises(ui.UIConfigError): ui.validate_config(config)


def test_protected_fields_unchanged():
    for key, snippets in {'catalog.service':['Генеральная уборка','3 500 ₽'], 'order.priority':['1 500 ₽','Доплаты за приоритет нет.'], 'order.confirm':['1 500 ₽','Пример описания задачи.'], 'requests.detail':['5 000 ₽','ФН-000125'], 'legal.menu':['редакция №2','Отдельное согласие добровольно.']}.items():
        entry=REGISTRY[key]
        screen=preview(entry,{f.id:'Новый '+f.id for f in entry.fields})
        for snippet in snippets: assert snippet in screen.text
    for key in ['order.priority','order.confirm','profile.confirm','legal.menu']:
        entry=REGISTRY[key]
        assert not {'paid','confirm','save','withdraw','terms','privacy','consent'} & {f.id for f in entry.fields}


def test_registry_routes(web,monkeypatch):
    client,employee,_=web
    state=bot_ui.Draft(0,ui.default_config())
    async def read(session): return state
    async def save(session,*,actor_id,expected_revision,config):
        nonlocal state
        assert actor_id==employee.id
        if expected_revision!=state.revision: raise ui.UIConfigError('Черновик уже изменён.')
        state=bot_ui.Draft(state.revision+1,ui.validate_config(config)); return state
    monkeypatch.setattr(bot_ui,'get_draft',read); monkeypatch.setattr(bot_ui,'save_draft',save)
    url='/bot-ui/screens/catalog.service'
    assert client.get(url).status_code==303
    sign_in(client)
    assert client.get(url).status_code==403
    employee.role='admin'
    assert client.get('/bot-ui/screens/unknown').status_code==404
    home=client.get('/bot-ui'); assert all('/bot-ui/screens/'+k in home.text for k in REGISTRY)
    for key in REGISTRY: assert client.get('/bot-ui/screens/'+key).status_code==200
    page=client.get(url)
    form={'csrf':csrf(page),'revision':0,**{'field.'+f.id:f.default for f in REGISTRY['catalog.service'].fields}}
    form['field.price_heading']='<script>alert(1)</script>'
    assert client.post(url,data={**form,'csrf':'bad'}).status_code==403
    assert client.post(url,data={**form,'field.callback':'req:new:5'}).status_code==400
    assert state.revision==0
    assert client.post(url,data=form).status_code==303
    assert state.revision==1
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in client.get(url).text
    assert '<script>alert(1)</script>' not in client.get(url).text
    assert client.post(url,data=form).status_code==400
    assert state.revision==1
    labels={b.action.value.split(':')[1]:b.text for row in HOME.rows for b in row}
    assert client.post('/bot-ui',data={'csrf':csrf(home),'revision':1,'screen_text':'Новое меню','layout':'single',**labels}).status_code==303
    assert state.revision==2 and ui.screen_values(state.config,'catalog.service')['price_heading']==form['field.price_heading']


async def test_registry_database(example):
    session,_,_,_,_,employee,_=example
    employee.role='admin'; await session.flush()
    before=await bot_ui.get_draft(session)
    values=ui.screen_values(before.config,'catalog.service'); values['price_heading']='Тариф по каталогу'
    config=ui.update_screen(before.config,'catalog.service',values)
    saved=await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=before.revision,config=config)
    assert saved==await bot_ui.get_draft(session)
    assert ui.screen_values(saved.config,'catalog.service')==values
    assert ui.home_from_config(saved.config)==ui.home_from_config(before.config)
