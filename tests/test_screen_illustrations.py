"""Transport contracts with aiogram methods mocked (no live Telegram requests)."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.bot.screens import HOME, CONTACT


def message(*, author=12, photo=False, markup=True, caption=None, reply=None, mid=10):
    return NS(bot=NS(id=12, delete_message=AsyncMock()), chat=NS(id=42, type='private'),
              from_user=NS(id=author), message_id=mid, photo=['photo'] if photo else None,
              caption=caption, reply_markup=object() if markup else None, reply_to_message=reply,
              answer_photo=AsyncMock(), answer=AsyncMock(), edit_text=AsyncMock(),
              edit_reply_markup=AsyncMock(), delete=AsyncMock())


async def test_photo_screen_replaces_photo_with_text():
    pytest.importorskip('aiogram')
    from app.bot.screen_renderer import show_screen
    old = message(photo=True)
    await show_screen(old, CONTACT, edit=True)
    old.answer.assert_awaited_once()
    old.delete.assert_awaited_once()
    old.edit_text.assert_not_awaited()
    old.answer_photo.assert_not_awaited()


async def test_photo_replacement_is_after_delivery():
    pytest.importorskip('aiogram')
    from app.bot.screen_renderer import show_screen
    old = message(photo=True)
    async def send(*args, **kwargs):
        old.delete.assert_not_awaited()
        assert kwargs['caption'] == 'Фото услуги'
        assert kwargs['reply_markup'].inline_keyboard
        return message(photo=True, mid=11)
    old.answer_photo.side_effect = send
    await show_screen(old, replace(HOME, text='Фото услуги', illustration=b'image'), edit=True)
    old.delete.assert_awaited_once()
    old.answer.assert_not_awaited()


async def test_long_screen_keeps_text_and_pairs_image():
    pytest.importorskip('aiogram')
    from app.bot.screen_renderer import show_screen, PAIR_CAPTION, edit_view, render
    old = message(photo=True)
    photo = message(photo=True, markup=False, caption=PAIR_CAPTION, mid=11)
    old.answer_photo.return_value = photo
    text = 'Описание\n' + 'а'*2000
    await show_screen(old, replace(HOME, text=text, illustration=b'image'), edit=True)
    assert old.answer_photo.call_args.kwargs['caption'] == PAIR_CAPTION
    assert old.answer_photo.call_args.kwargs['reply_markup'] is None
    assert old.answer.call_args.args[0] == text
    assert old.answer.call_args.kwargs['reply_parameters'].message_id == photo.message_id
    old.delete.assert_awaited_once()
    active = message(reply=photo, mid=12)
    await edit_view(active, *render(CONTACT))
    active.edit_text.assert_awaited_once()
    active.bot.delete_message.assert_awaited_once_with(chat_id=42, message_id=11)
    active.delete.assert_not_awaited()


async def test_client_photo_never_deleted():
    pytest.importorskip('aiogram')
    from app.bot.screen_renderer import retire_illustrated_screen, PAIR_CAPTION, edit_view, render
    user_photo = message(author=42, photo=True, markup=False, caption=PAIR_CAPTION, mid=9)
    await retire_illustrated_screen(user_photo)
    user_photo.delete.assert_not_awaited()
    active = message(reply=user_photo)
    await edit_view(active, *render(CONTACT))
    active.bot.delete_message.assert_not_awaited()


async def test_deletion_failure_does_not_break_navigation():
    pytest.importorskip('aiogram')
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import DeleteMessage
    from app.bot.screen_renderer import show_screen
    old = message(photo=True)
    old.delete.side_effect = TelegramBadRequest(method=DeleteMessage(chat_id=42, message_id=10), message="message can't be deleted")
    await show_screen(old, CONTACT, edit=True)
    old.answer.assert_awaited_once()
    old.edit_reply_markup.assert_awaited_once_with(reply_markup=None)


async def test_failed_long_text_delivery_cleans_new_image():
    pytest.importorskip('aiogram')
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage
    from app.bot.screen_renderer import show_screen, PAIR_CAPTION
    old = message()
    photo = message(photo=True, markup=False, caption=PAIR_CAPTION, mid=11)
    old.answer_photo.return_value = photo
    old.answer.side_effect = TelegramBadRequest(method=SendMessage(chat_id=42, text='x'), message='bad reply')
    text = 'а'*1500
    await show_screen(old, replace(HOME, text=text, illustration=b'image'), edit=True)
    photo.delete.assert_awaited_once()
    assert old.edit_text.call_args.args[0] == text
    old.delete.assert_not_awaited()
