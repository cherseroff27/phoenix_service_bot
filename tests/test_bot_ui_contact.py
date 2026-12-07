from copy import deepcopy
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from app.bot.screens import CONTACT, CONTACT_UNSET, HOME
from app.bot.ui_config import (default_config, validate_config, update_contact_phone,
    update_screen, screen_values, UIConfigError)
from app.bot.ui_runtime import apply_screen, present, use_config
from app.bot.ui_simulator import build_simulation
from app.services import bot_ui, bot_ui_versions as versions
from app.services.bot_ui_runtime import RuntimeUI
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_requests import example  # noqa: F401


@pytest.mark.parametrize('value', ['+79901234567', '89901234567', '79901234567',
    '9901234567', '+7 (990) 123-45-67', '8 990 123 45 67'])
def test_contact_normalization(value):
    cfg = default_config()
    changed = update_contact_phone(cfg, value)
    assert changed['contact_phone'] == '+79901234567'
    assert cfg == default_config() and 'contact_phone' not in cfg
    assert validate_config(changed) == changed


@pytest.mark.parametrize('value', ['+12025550123', '123', '89901234567 доб 1',
    '<script>', '89901234567\n89901234567', '9'*65, None, True])
def test_invalid_input(value):
    with pytest.raises(UIConfigError):
        update_contact_phone(default_config(), value)


@pytest.mark.parametrize('value', ['89901234567', ' ', None, True, '+79901234567\n', ['+79901234567']])
def test_invalid_persisted_phone(value):
    cfg = default_config(); cfg['contact_phone'] = value
    with pytest.raises(UIConfigError):
        validate_config(cfg)


def test_contact_render_and_old_config_unchanged():
    original = default_config()
    old_hash = versions.digest(original)
    assert versions.verified_config(NS(config=original, content_hash=old_hash)) == original
    cfg = update_contact_phone(original, '+79901234567')
    assert versions.digest(cfg) != old_hash
    assert apply_screen(CONTACT, original) == CONTACT
    styled = apply_screen(CONTACT, cfg)
    assert 'Телефон диспетчерской: +79901234567' in styled.text
    assert CONTACT_UNSET not in styled.text and styled.rows == CONTACT.rows
    assert apply_screen(HOME, cfg) == HOME
    fields = screen_values(cfg, 'contact'); fields['heading'] = 'Наши контакты'
    cfg = update_screen(cfg, 'contact', fields)
    styled = apply_screen(CONTACT, cfg)
    assert styled.text.startswith('Наши контакты\n') and styled.text.endswith('+79901234567')
    for paid in (True, False):
        assert build_simulation(cfg, paid_enabled=paid)['nodes']['contact']['text'] == styled.text
    cleared = update_contact_phone(cfg, '')
    assert 'contact_phone' not in cleared
    assert CONTACT_UNSET in apply_screen(CONTACT, cleared).text
    assert cfg['contact_phone'] == '+79901234567'


def test_contact_web(web, monkeypatch):
    client, employee, _ = web
    state = bot_ui.Draft(0, default_config())
    async def read(session): return state
    async def save(session, *, actor_id, expected_revision, config):
        nonlocal state
        assert actor_id == employee.id
        if expected_revision != state.revision:
            raise UIConfigError('Черновик уже изменён.')
        state = bot_ui.Draft(state.revision+1, validate_config(config))
        return state
    monkeypatch.setattr(bot_ui, 'get_draft', read)
    monkeypatch.setattr(bot_ui, 'save_draft', save)
    url = '/bot-ui/screens/contact'
    assert client.get(url).status_code == 303
    sign_in(client)
    assert client.get(url).status_code == 403
    employee.role = 'admin'
    page = client.get(url)
    assert page.status_code == 200 and 'name="contact_phone"' in page.text
    form = {'csrf':csrf(page), 'revision':0, **{'field.'+k:v for k,v in screen_values(state.config,'contact').items()}, 'contact_phone':'8 (990) 123-45-67'}
    assert client.post(url, data={**form, 'csrf':'bad'}).status_code == 403
    assert client.post(url, data={**form, 'contact_phone':'<script>'}).status_code == 400
    assert state.revision == 0
    assert client.post(url, data=form).status_code == 303
    assert state.config['contact_phone'] == '+79901234567'
    page = client.get(url)
    assert 'Телефон диспетчерской: +79901234567' in page.text
    assert client.post(url, data=form).status_code == 400
    other = '/bot-ui/screens/profile'
    profile = {'csrf':csrf(page), 'revision':1, **{'field.'+k:v for k,v in screen_values(state.config,'profile').items()}}
    assert client.post(other, data={**profile,'contact_phone':''}).status_code == 400
    assert client.post(other, data=profile).status_code == 303
    assert state.config['contact_phone'] == '+79901234567'
    assert client.post(url, data={**form, 'revision':2, 'contact_phone':''}).status_code == 303
    assert 'contact_phone' not in state.config
    assert CONTACT_UNSET in client.get(url).text
    employee.role = 'dispatcher'
    assert client.post(url, data={**form,'revision':3}).status_code == 403


async def test_contact_published_only_database(example):
    session, _, _, _, _, employee, _ = example
    employee.role = 'admin'; await session.flush()
    @asynccontextmanager
    async def factory(): yield session
    runtime = RuntimeUI(factory)
    selected = await versions.selected_id(session)
    draft = await bot_ui.get_draft(session)
    baseline = await runtime.load()
    cfg = update_contact_phone(default_config(), '+79901234567')
    first = await bot_ui.save_draft(session, actor_id=employee.id, expected_revision=draft.revision, config=cfg)
    assert await runtime.load() == baseline
    version = await versions.select_version(session, actor_id=employee.id, expected_selected=selected,
        expected_draft=first.revision, action='publish')
    with use_config(await runtime.load()):
        assert present(CONTACT).text.endswith('+79901234567')
    second = await bot_ui.save_draft(session, actor_id=employee.id, expected_revision=first.revision,
        config=update_contact_phone(cfg, ''))
    assert (await runtime.load())['contact_phone'] == '+79901234567'
    cleared = await versions.select_version(session, actor_id=employee.id, expected_selected=version,
        expected_draft=second.revision, action='publish')
    with use_config(await runtime.load()): assert present(CONTACT) == CONTACT
    restored = await versions.select_version(session, actor_id=employee.id, expected_selected=cleared,
        expected_draft=second.revision, action='restore', source_id=version)
    assert restored > cleared and (await runtime.load())['contact_phone'] == '+79901234567'
    assert (await bot_ui.get_draft(session)).config == second.config
    await versions.select_version(session, actor_id=employee.id, expected_selected=restored,
        expected_draft=second.revision, action='default')
    with use_config(await runtime.load()): assert present(CONTACT) == CONTACT
