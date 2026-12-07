import json
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.bot import ui_config as ui
from app.bot.ui_layout import compose, default_composition, parts
from app.bot.ui_registry import REGISTRY, defaults
from app.bot.screens import HOME
from app.services import bot_ui
from test_dispatch_web import web, sign_in, csrf  # noqa: F401


def labels():
    return {b.action.value:b.text for r in HOME.rows for b in r}


def test_home_custom_layout():
    config = ui.update_home(ui.default_config(), 'Меню', labels(), 'custom',
        [['nav:legal','nav:profile','nav:catalog'],['nav:contact','nav:requests']])
    screen = ui.home_from_config(config)
    assert [b.action.value for b in screen.rows[0]] == ['nav:legal','nav:profile','nav:catalog']
    assert ui.layout_name(screen) == 'custom'
    assert ui.validate_config(config) == config


@pytest.mark.parametrize('rows',[[],[['nav:legal']], [['nav:legal']]*5, [list(labels())], [['req:new:1'],['nav:profile','nav:catalog'],['nav:contact','nav:requests']], None, ['bad']])
def test_invalid_home_layout(rows):
    with pytest.raises(ui.UIConfigError):
        ui.update_home(ui.default_config(),'Меню',labels(),'custom',rows)


@pytest.mark.parametrize('key', tuple(REGISTRY))
def test_default_composition_and_protected_rows(key):
    entry = REGISTRY[key]
    original = default_composition(entry)
    assert compose(entry, defaults(entry), original) == entry.sample
    changed = []
    for group in original:
        flat = list(reversed([x for r in group for x in r]))
        changed.append([flat[i:i+3] for i in range(0,len(flat),3)])
    cfg = ui.update_screen(ui.default_config(),key,defaults(entry),changed)
    screen = compose(entry, defaults(entry), cfg['screens'][key]['composition'])
    assert set(b.action.value for r in screen.rows for b in r) == set(b.action.value for r in entry.sample.rows for b in r)
    fixed = [p['fixed'] for p in parts(entry) if 'fixed' in p]
    assert [r for r in screen.rows if r in fixed] == fixed
    assert screen.text == entry.sample.text


@pytest.mark.parametrize('kind',['missing','duplicate','unknown','protected','too_wide','empty','null','wrong_type'])
def test_reject_invalid_layout(kind):
    key='profile.confirm'; entry=REGISTRY[key]; original=default_composition(entry)
    bad=deepcopy(original)
    if kind=='missing': bad[0].pop()
    elif kind=='duplicate': bad[0][0].append(bad[0][0][0])
    elif kind=='unknown': bad[0][0][0]='nav:catalog'
    elif kind=='protected': bad[0][0][0]='save'
    elif kind=='too_wide': bad[0]=[['name','phone','cancel','save']]
    elif kind=='empty': bad[0].append([])
    elif kind=='null': bad=None
    elif kind=='wrong_type': bad={}
    cfg=ui.update_screen(ui.default_config(),key,defaults(entry))
    cfg['screens'][key]['composition']=bad
    with pytest.raises(ui.UIConfigError): ui.validate_config(cfg)


def test_multiple_saves_preserve_composition():
    entry=REGISTRY['catalog.service']; values=defaults(entry)
    layout=[[['home','directions'],['back','order']]]
    cfg=ui.update_screen(ui.default_config(),entry.key,values,layout)
    cfg=ui.update_home(cfg,'New',labels(),'single')
    values['order']='Заказать'
    cfg=ui.update_screen(cfg,entry.key,values)
    assert cfg['screens'][entry.key]['composition']==layout
    assert compose(entry,values,layout).rows[-1][-1].text=='Заказать'


def test_layout_http(web,monkeypatch):
    client,employee,_=web
    state=bot_ui.Draft(0,ui.default_config())
    async def read(session): return state
    async def save(session,*,actor_id,expected_revision,config):
        nonlocal state
        assert actor_id==employee.id
        if expected_revision!=state.revision: raise ui.UIConfigError('Черновик уже изменён.')
        state=bot_ui.Draft(state.revision+1,ui.validate_config(config)); return state
    monkeypatch.setattr(bot_ui,'get_draft',read); monkeypatch.setattr(bot_ui,'save_draft',save)
    sign_in(client); assert client.get('/bot-ui').status_code==403
    employee.role='admin'; home=client.get('/bot-ui')
    assert 'bot-ui.js' in home.text and 'data-spec' in home.text
    assert client.get('/static/bot-ui.js').status_code==200
    form={'csrf':csrf(home),'revision':0,'screen_text':'Новое меню','layout':'custom',**{k.split(':')[1]:v for k,v in labels().items()},'composition':json.dumps([list(labels())[:3],list(labels())[3:]])}
    assert client.post('/bot-ui',data={**form,'composition':'[null]'}).status_code==400
    assert client.post('/bot-ui',data={**form,'extra':'bad'}).status_code==400
    assert client.post('/bot-ui',data=form).status_code==303
    assert ui.layout_name(ui.home_from_config(state.config))=='custom'
    path='/bot-ui/screens/profile.confirm'; response=client.get(path)
    form={'csrf':csrf(response),'revision':1,**{'field.'+f.id:f.default for f in REGISTRY['profile.confirm'].fields},'composition':json.dumps([[['cancel','name','phone']]])}
    assert client.post(path,data={**form,'composition':'[[["save","name","phone"]]]'}).status_code==400
    assert client.post(path,data=form).status_code==303
    assert state.config['screens']['profile.confirm']['composition']==[[['cancel','name','phone']]]
    assert client.post(path,data=form).status_code==400
    assert state.revision==2
