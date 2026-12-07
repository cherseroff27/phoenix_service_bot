"""Telegram adapter for screens; never executes business operations."""
import asyncio
import logging

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramServerError, TelegramRetryAfter, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove, BufferedInputFile

from app.bot.screens import Screen
from app.bot.ui_runtime import present, configured_media

log = logging.getLogger(__name__)


def render(screen: Screen):
    screen = present(screen)
    return screen.text, InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=button.text, callback_data=button.action.value) for button in row]
        for row in screen.rows
    ])


async def edit_view(message, text, keyboard):
    """Edit a bot screen; only known edit limitations allow a fresh message."""
    try:
        await message.edit_text(text, reply_markup=keyboard, parse_mode=None)
    except TelegramBadRequest as exc:
        error = str(exc).lower()
        if 'message is not modified' in error:
            return
        if any(reason in error for reason in ("message can't be edited", 'message to edit not found', 'there is no text in the message to edit')):
            await message.answer(text, reply_markup=keyboard, parse_mode=None)
        else:
            raise


async def show_screen(message, screen: Screen, *, edit=False, notice=None, remove_keyboard=True):
    text, keyboard = render(screen)
    if not edit and remove_keyboard:
        # Telegram cannot combine ReplyKeyboardRemove and InlineKeyboardMarkup.
        await message.answer(notice or 'Главное меню открыто.', reply_markup=ReplyKeyboardRemove(), parse_mode=None)
    image = configured_media(screen.key)
    if image:
        # Separate photo and text keep the full 4096-unit text allowance.
        # Photos are decorative; failure must not block the actual screen.
        try:
            await asyncio.wait_for(message.answer_photo(BufferedInputFile(image, filename='phoenix.jpg')), timeout=5)
        except (TelegramBadRequest, TelegramNetworkError, TelegramServerError,
                TelegramRetryAfter, TelegramForbiddenError, TimeoutError) as exc:
            log.warning('Optional screen image not delivered: %s', type(exc).__name__)
        else:
            await message.answer(text, reply_markup=keyboard, parse_mode=None)
            if edit:
                # Only clear the previous keyboard after the replacement exists.
                try:
                    await message.edit_reply_markup(reply_markup=None)
                except (TelegramBadRequest, TelegramNetworkError, TelegramServerError,
                        TelegramRetryAfter, TelegramForbiddenError) as exc:
                    log.warning('Previous keyboard could not be cleared: %s', type(exc).__name__)
            return
    if edit:
        await edit_view(message, text, keyboard)
    else:
        await message.answer(text, reply_markup=keyboard, parse_mode=None)
