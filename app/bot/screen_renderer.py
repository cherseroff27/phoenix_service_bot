"""Telegram adapter for screens; never executes business operations."""
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove

from app.bot.screens import Screen


def render(screen: Screen):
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


async def show_screen(message, screen: Screen, *, edit=False, notice=None):
    text, keyboard = render(screen)
    if edit:
        await edit_view(message, text, keyboard)
    else:
        # Telegram cannot combine ReplyKeyboardRemove and InlineKeyboardMarkup.
        # On entry from a legacy/text workflow, remove its reply keyboard separately.
        await message.answer(notice or 'Главное меню открыто.', reply_markup=ReplyKeyboardRemove(), parse_mode=None)
        await message.answer(text, reply_markup=keyboard, parse_mode=None)
