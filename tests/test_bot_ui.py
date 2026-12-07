from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from app.bot import ui_config as ui
from app.bot.screens import HOME
from app.services import bot_ui
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_requests import example  # noqa: F401


def labels():
    return {b.action.value: b.text for row in HOME.rows for b in row}


def test_default_matches_live_home():
    a = ui.default_config()
    assert ui.home_from_config(a) == HOME
    a['screens']['home']['text'] = 'Changed'
    assert ui.home_from_config(ui.default_config()) == HOME


@pytest.mark.parametrize('layout,lengths',[('single',[1]*5),('double',[2,2,1]),('mixed',[1,2,1,1])])
def test_form_layout(layout,lengths):
    cfg = ui.form_config('Привет\r\nмир', labels(), layout)
    screen = ui.home_from_config(cfg)
    assert screen.text == 'Привет\nмир'
    assert [len(row) for row in screen.rows] == lengths
    assert ui.layout_name(screen) == layout
    assert {b.action.value for row in screen.rows for b in row} == set(labels())
    assert HOME.text != screen.text


@pytest.mark.parametrize('raw',['', '  ', 'x'*4097, '😀'*2049, '\x00', '\ud800', 'a\r'])
def test_bad_text(raw):
    with pytest.raises(ui.UIConfigError):
        ui.form_config(raw, labels(), 'mixed')


@pytest.mark.parametrize('raw',['', 'x'*65, '😀'*33, 'a\nb', '\x01'])
def test_bad_button(raw):
    values = labels(); values['nav:catalog'] = raw
    with pytest.raises(ui.UIConfigError):
        ui.form_config('Hello', values, 'mixed')


@pytest.mark.parametrize('kind',['version','bool_version','unknown','screen','extra_button_key','unknown_action','duplicate','missing','row_type','empty_row','too_many','action_type'])
def test_invalid_config(kind):
    cfg = ui.default_config(); screen = cfg['screens']['home']; rows = screen['rows']
    if kind == 'version': cfg['schema_version'] = 2
    elif kind == 'bool_version': cfg['schema_version'] = True
    elif kind == 'unknown': cfg['publish'] = True
    elif kind == 'screen': cfg['screens']['fake'] = screen.copy()
    elif kind == 'extra_button_key': rows[0][0]['url'] = 'https://example.com'
    elif kind == 'unknown_action': rows[0][0]['action'] = 'req:new:1'
    elif kind == 'duplicate': rows[0][0]['action'] = rows[1][0]['action']
    elif kind == 'missing': rows.pop()
    elif kind == 'row_type': rows[0] = 'bad'
    elif kind == 'empty_row': rows[0] = []
    elif kind == 'too_many': rows[0] *= 4
    elif kind == 'action_type': rows[0][0]['action'] = []
    with pytest.raises(ui.UIConfigError):
        ui.validate_config(cfg)


def test_config_literal_and_copy():
    cfg = ui.form_config('{{ employee.password_hash }} <script>bad</script>', labels(), 'mixed')
    result = ui.validate_config(cfg)
    assert result == cfg and result is not cfg
    assert ui.home_from_config(result).text == '{{ employee.password_hash }} <script>bad</script>'
    result['screens']['home']['rows'][0][0]['text'] = 'changed'
    assert result != cfg


async def test_draft_default_no_write():
    session = NS(scalar=AsyncMock(return_value=None), add=Mock(), flush=AsyncMock())
    draft = await bot_ui.get_draft(session)
    assert draft.revision == 0 and draft.config == ui.default_config()
    session.add.assert_not_called(); session.flush.assert_not_awaited()


@pytest.mark.parametrize('actor',[None,NS(is_active=False,role='admin'),NS(is_active=True,role='dispatcher')])
async def test_write_denied(actor):
    session=NS(scalar=AsyncMock(return_value=actor),execute=AsyncMock())
    with pytest.raises(ui.UIConfigError, match='Доступ'):
        await bot_ui.save_draft(session,actor_id=1,expected_revision=0,config=ui.default_config())
    session.execute.assert_not_awaited()


async def test_stale_draft():
    row=NS(revision=2,config=ui.default_config())
    session=NS(scalar=AsyncMock(side_effect=[NS(id=1,is_active=True,role='admin'),row]),execute=AsyncMock(),flush=AsyncMock())
    with pytest.raises(ui.UIConfigError, match='уже изменён'):
        await bot_ui.save_draft(session,actor_id=1,expected_revision=1,config=ui.default_config())
    assert row.revision == 2
    session.flush.assert_not_awaited()


def test_editor_permissions_and_escape(web, monkeypatch):
    client, employee, _ = web
    read=AsyncMock(return_value=bot_ui.Draft(0,ui.form_config('<script>alert(1)</script>',labels(),'mixed')))
    save=AsyncMock()
    monkeypatch.setattr(bot_ui,'get_draft',read); monkeypatch.setattr(bot_ui,'save_draft',save)
    assert client.get('/bot-ui').status_code == 303
    sign_in(client)
    assert client.get('/bot-ui').status_code == 403
    employee.role='admin'
    page=client.get('/bot-ui')
    assert page.status_code == 200 and '&lt;script&gt;' in page.text and '<script>alert(1)</script>' not in page.text
    form={'csrf':'bad','revision':0,'screen_text':'Проверка','layout':'single',**{k.split(':')[1]:v for k,v in labels().items()}}
    assert client.post('/bot-ui',data=form).status_code == 403
    save.assert_not_awaited()
    form['csrf']=csrf(page)
    assert client.post('/bot-ui',data=form).status_code == 303
    assert save.call_args.kwargs['expected_revision'] == 0
    assert ui.home_from_config(save.call_args.kwargs['config']).text == 'Проверка'
    form['layout']='unsafe'
    assert client.post('/bot-ui',data=form).status_code == 400
    assert save.await_count == 1


async def test_bot_ui_database(example):
    session,_,_,_,_,employee,_=example
    employee.role='admin'; await session.flush()
    before=await bot_ui.get_draft(session)
    cfg=ui.form_config('Новый черновик',labels(),'double')
    saved=await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=before.revision,config=cfg)
    assert saved.revision==before.revision+1
    assert await bot_ui.get_draft(session)==saved
    with pytest.raises(ui.UIConfigError,match='уже изменён'):
        await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=before.revision,config=cfg)
    assert ui.home_from_config(ui.default_config()) == HOME
