from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.bot.screens import Button, CONTACT, HOME, HOME_BUTTON, Navigation, Screen, profile_screen


def test_home_contains_all_client_sections():
    assert {b.action for row in HOME.rows for b in row} == {
        Navigation.CATALOG, Navigation.REQUESTS, Navigation.PROFILE, Navigation.CONTACT, Navigation.LEGAL,
    }
    assert all(len(a.value.encode()) <= 64 for a in Navigation)
    assert CONTACT.rows[-1] == (HOME_BUTTON,)


def test_profile_uses_literal_data():
    screen = profile_screen('Имя <&>', '79900000000')
    assert 'Имя <&>' in screen.text
    assert screen.rows[0][0].action == Navigation.EDIT_PROFILE
    assert screen.rows[-1] == (HOME_BUTTON,)


@pytest.mark.parametrize('label,action', [('', Navigation.HOME), ('x'*65, Navigation.HOME), ('ok', 'req:ok:bad')])
def test_reject_bad_button(label, action):
    with pytest.raises(ValueError):
        Button(label, action)


@pytest.mark.parametrize('changes', [{'text': ''}, {'text': '🔥'*2049}, {'rows': ()}, {'rows': ((HOME_BUTTON, HOME_BUTTON),)}, {'rows': ((HOME_BUTTON,)*4,)}])
def test_reject_invalid_screen(changes):
    with pytest.raises(ValueError):
        replace(HOME, **changes)


@pytest.mark.parametrize('error,answer_count,raises', [(None,0,False), ('message is not modified',0,False), ("message can't be edited",1,False), ('message to edit not found',1,False), ('bad request: unexpected',0,True)])
async def test_edit_transport(error, answer_count, raises):
    pytest.importorskip('aiogram')
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import EditMessageText
    from app.bot.screen_renderer import render, edit_view
    text, keyboard = render(HOME)
    msg = NS(edit_text=AsyncMock(), answer=AsyncMock())
    if error:
        msg.edit_text.side_effect = TelegramBadRequest(method=EditMessageText(text='x'), message=error)
    if raises:
        with pytest.raises(TelegramBadRequest):
            await edit_view(msg, text, keyboard)
    else:
        await edit_view(msg, text, keyboard)
    assert msg.answer.await_count == answer_count
    assert msg.edit_text.call_args.kwargs['parse_mode'] is None


async def test_entry_removes_legacy_keyboard_and_renders_home():
    pytest.importorskip('aiogram')
    from aiogram.types import ReplyKeyboardRemove, InlineKeyboardMarkup
    from app.bot.screen_renderer import show_screen
    msg = NS(answer=AsyncMock(), edit_text=AsyncMock())
    await show_screen(msg, HOME, notice='Готово')
    assert msg.answer.await_count == 2
    assert isinstance(msg.answer.await_args_list[0].kwargs['reply_markup'], ReplyKeyboardRemove)
    assert isinstance(msg.answer.await_args_list[1].kwargs['reply_markup'], InlineKeyboardMarkup)
    msg.edit_text.assert_not_awaited()


@pytest.mark.parametrize('chat_id,active,fsm,prompt,action,allowed', [
    (42,True,None,None,'nav:home',True),
    (43,True,None,None,'nav:home',False),
    (42,False,None,None,'nav:home',False),
    (42,True,'RequestDraft:confirm',None,'nav:home',False),
    (42,True,None,{'nonce':'x'},'nav:home',False),
    (42,True,None,None,'nav:unknown',False),
])
async def test_navigation_guards(monkeypatch, chat_id, active, fsm, prompt, action, allowed):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    monkeypatch.setattr(client, 'Message', NS)
    monkeypatch.setattr(client, 'get_user', AsyncMock(return_value=NS(is_active=active)))
    show = AsyncMock()
    monkeypatch.setattr(client, 'show_screen', show)
    @asynccontextmanager
    async def sessions(): yield 'session'
    state = NS(get_state=AsyncMock(return_value=fsm), get_data=AsyncMock(return_value={'legal_prompt':prompt}), clear=AsyncMock())
    query = NS(message=NS(chat=NS(type='private', id=chat_id)), from_user=NS(id=42), data=action, answer=AsyncMock())
    await client.navigate_screen(query,state,sessions)
    assert show.await_count == int(allowed)
    state.clear.assert_not_awaited()
    if allowed:
        show.assert_awaited_once_with(query.message, HOME, edit=True)
    else:
        assert query.answer.await_args.kwargs['show_alert']


async def test_inline_edit_preserves_legal_gate(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    monkeypatch.setattr(client, 'Message', NS)
    monkeypatch.setattr(client, 'get_user', AsyncMock(return_value=NS(is_active=True)))
    require = AsyncMock(return_value=False)
    begin = AsyncMock()
    monkeypatch.setattr(client.legal_flow, 'require', require)
    monkeypatch.setattr(client, 'begin_profile_edit', begin)
    @asynccontextmanager
    async def sessions(): yield 'session'
    state = NS(get_state=AsyncMock(return_value=None),get_data=AsyncMock(return_value={}))
    query = NS(message=NS(chat=NS(type='private', id=42)), from_user=NS(id=42),data='nav:edit',answer=AsyncMock())
    await client.navigate_screen(query,state,sessions)
    require.assert_awaited_once_with(query.message,state,sessions,42,continuation='edit')
    begin.assert_not_awaited()
