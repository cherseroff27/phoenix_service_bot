import json
from html.parser import HTMLParser
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.bot import ui_config as ui
from app.bot.ui_layout import default_composition
from app.bot.ui_registry import REGISTRY, defaults
from app.bot.ui_simulator import build_simulation, configured_sample
from app.bot.screens import HOME
from app.services import bot_ui
from test_dispatch_web import web, sign_in  # noqa: F401


def buttons(graph, node):
    page = graph['nodes'][node]
    return [b for row in page['rows'] for b in row] + page['extra']


def next_node(graph, node, label):
    return next(b['next'] for b in buttons(graph,node) if b['text']==label)


@pytest.mark.parametrize('paid',[True, False])
def test_graph_closed_and_reachable(paid):
    cfg=ui.default_config(); before=deepcopy(cfg)
    graph=build_simulation(cfg,paid_enabled=paid)
    assert cfg==before
    seen=set(); pending=list(graph['starts'])
    while pending:
        node=pending.pop()
        if node in seen: continue
        seen.add(node)
        pending.extend(b['next'] for b in buttons(graph,node))
    assert seen==set(graph['nodes'])
    assert {n['screen'] for n in graph['nodes'].values()}=={'home',*REGISTRY,None}
    assert all(set(b)=={'text','next'} for n in seen for b in buttons(graph,n))
    assert '00000000000000000000000000000000' not in json.dumps(graph)


@pytest.mark.parametrize('key', ['home',*REGISTRY])
def test_registry_and_simulator_sample_same(key):
    cfg=ui.default_config()
    if key=='home':
        labels={b.action.value:b.text for row in HOME.rows for b in row}
        cfg=ui.update_home(cfg,'Изменённый текст',labels,'custom',[list(reversed(list(labels)))[:3],list(reversed(list(labels)))[3:]])
        sample=configured_sample(cfg,key)
        assert sample.text=='Изменённый текст'
    else:
        entry=REGISTRY[key]; values=defaults(entry)
        for f in entry.fields: values[f.id]='Проверка '+f.id
        comp=[]
        for group in default_composition(entry):
            slots=[s for row in group for s in row][::-1]
            comp.append([slots[i:i+3] for i in range(0,len(slots),3)])
        cfg=ui.update_screen(cfg,key,values,comp)
        sample=configured_sample(cfg,key)
    g=build_simulation(cfg)
    if key in ('profile.name','profile.phone','profile.confirm','order.priority','order.comment','order.confirm','order.materials'):
        # Variants use real builder with different synthetic input.
        matches=[n for n in g['nodes'].values() if n['screen']==key]
        assert matches
        if key in ('profile.confirm','order.materials'): assert any(n['text']==sample.text for n in matches)
    else:
        assert g['nodes'][key]['text']==sample.text
        assert [[b['text'] for b in r] for r in g['nodes'][key]['rows']]==[[b.text for b in r] for r in sample.rows]


@pytest.mark.parametrize('mode',['new','repeat'])
@pytest.mark.parametrize('choice',['normal','urgent','paid'])
def test_order_scenarios(mode,choice):
    graph=build_simulation(ui.default_config()); prefix='order.'+mode
    node=prefix+'.priority'
    assert prefix+'.comment.'+choice in [b['next'] for b in buttons(graph,node)]
    node=prefix+'.comment.'+choice
    assert next_node(graph,node,'Отправить тестовый комментарий')==prefix+'.confirm.'+choice
    node=prefix+'.confirm.'+choice
    assert ('+1 500 ₽' in graph['nodes'][node]['text']) == (choice=='paid')
    assert next_node(graph,node,'✅ Подтвердить заявку')=='order.success'
    assert next_node(graph,node,'✏ Изменить комментарий')==prefix+'.comment.'+choice
    keep=next_node(graph,node,'‹ Изменить приоритет')
    assert keep==prefix+'.priority.keep'
    assert prefix+'.confirm.normal' in [b['next'] for b in buttons(graph,keep)]
    assert next_node(graph,node,'✖ Отменить оформление')=='home'
    assert next_node(graph,prefix+'.priority','‹ К истории' if mode=='repeat' else '‹ К услуге')==('requests.history' if mode=='repeat' else 'catalog.service')


def test_disabled_fee_and_old_history():
    graph=build_simulation(ui.default_config(),paid_enabled=False)
    assert not any(node.endswith('.paid') for node in graph['nodes'])
    for mode in ('new','repeat'):
        assert not any('Внеочередной вызов +' in b['text'] for b in buttons(graph,'order.'+mode+'.priority'))
    assert '+1 500 ₽' in graph['nodes']['requests.detail']['text']


def test_registration_and_profile_edit():
    g=build_simulation(ui.default_config())
    assert next_node(g,'registration.name','Ввести тестовые ФИО')=='registration.phone'
    assert next_node(g,'registration.phone','Ввести тестовый телефон')=='registration.confirm'
    assert next_node(g,'registration.confirm','✏ Изменить ФИО')=='registration.name.revise'
    assert next_node(g,'registration.name.revise','Ввести тестовые ФИО')=='registration.confirm'
    assert next_node(g,'registration.confirm','✅ Сохранить')=='profile'
    assert next_node(g,'profile','✏ Изменить профиль')=='edit.confirm'
    assert next_node(g,'edit.confirm','✏ Изменить телефон')=='edit.phone'
    assert next_node(g,'edit.phone','✖ Отмена')=='profile'


def test_active_and_history_and_legal():
    g=build_simulation(ui.default_config())
    assert next_node(g,'requests.active','📁 История')=='requests.history'
    assert not any(b['next']=='order.repeat.priority' for b in buttons(g,'requests.detail.active'))
    assert next_node(g,'requests.detail','🔁 Повторить заказ')=='order.repeat.priority'
    assert next_node(g,'requests.detail.active','↻ Обновить')=='requests.detail.active'
    for k in ('terms','privacy','consent','withdraw'):
        page=g['nodes']['legal.'+k]
        assert page['screen'] is None and 'Юридических действий' in page['text']
        assert next_node(g,'legal.'+k,'‹ Все документы')=='legal.menu'


class GraphParser(HTMLParser):
    graphs=None
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if 'data-graphs' in attrs: self.graphs=json.loads(attrs['data-graphs'])


def test_simulator_http_readonly_and_escape(web,monkeypatch):
    client,employee,_=web
    cfg=ui.default_config(); cfg['screens']['home']['text']='<script>alert(1)</script> "test"'
    read=AsyncMock(return_value=bot_ui.Draft(9,cfg)); save=AsyncMock()
    monkeypatch.setattr(bot_ui,'get_draft',read); monkeypatch.setattr(bot_ui,'save_draft',save)
    assert client.get('/bot-ui/simulator').status_code==303
    sign_in(client)
    assert client.get('/bot-ui/simulator').status_code==403
    read.assert_not_awaited()
    employee.role='admin'
    response=client.get('/bot-ui/simulator')
    assert response.status_code==200 and response.headers['cache-control']=='no-store'
    assert '<script>alert(1)</script>' not in response.text
    assert 'черновик №9' in response.text
    parser=GraphParser(); parser.feed(response.text)
    assert parser.graphs['paid']['nodes']['home']['text']==cfg['screens']['home']['text']
    assert client.post('/bot-ui/simulator').status_code==405
    assert client.get('/static/bot-ui-simulator.js').status_code==200
    save.assert_not_awaited()
    assert '/bot-ui/simulator' in client.get('/bot-ui').text
