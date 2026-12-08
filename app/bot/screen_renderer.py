"""Telegram adapter: replace illustrated screens without deleting client messages."""
import asyncio
import logging

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramServerError, TelegramRetryAfter, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove, BufferedInputFile, ReplyParameters

from app.bot.screens import Screen
from app.bot.ui_runtime import present, configured_media

log = logging.getLogger(__name__)
MEDIA_ERRORS = (TelegramBadRequest, TelegramNetworkError, TelegramServerError,
                TelegramRetryAfter, TelegramForbiddenError, TimeoutError)
CAPTION_LIMIT = 1024
# A distinct caption identifies only images sent by this adapter for long screens.
PAIR_CAPTION = 'Иллюстрация к экрану Феникс Сервис'


def render(screen: Screen):
    screen = present(screen)
    return screen.text, InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=button.text, callback_data=button.action.value) for button in row]
        for row in screen.rows
    ])


def own_message(message, bot=None):
    author = getattr(message, 'from_user', None)
    chat = getattr(message, 'chat', None)
    bot = bot or getattr(message, 'bot', None)
    return bool(author and bot and chat and chat.type == 'private' and author.id == bot.id)


def illustrated(message):
    return own_message(message) and bool(getattr(message, 'photo', None)) and bool(getattr(message, 'reply_markup', None))


def paired_photo(message):
    reply = getattr(message, 'reply_to_message', None)
    if (own_message(message) and reply is not None and own_message(reply, message.bot)
            and message.chat.id == reply.chat.id and reply.message_id < message.message_id
            and getattr(reply, 'photo', None) and getattr(reply, 'caption', None) == PAIR_CAPTION
            and not getattr(reply, 'reply_markup', None)):
        return reply
    return None


async def clear_keyboard(message):
    try:
        await message.edit_reply_markup(reply_markup=None)
    except MEDIA_ERRORS as exc:
        log.warning('Previous keyboard could not be cleared: %s', type(exc).__name__)


async def delete_photo(message, *, bot=None):
    try:
        if bot is None:
            await message.delete()
        else:
            await bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
        return True
    except MEDIA_ERRORS as exc:
        # Telegram may reject deletion of old messages; never block navigation.
        log.warning('Previous illustration could not be removed: %s', type(exc).__name__)
        return False


async def remove_pair(message):
    photo = paired_photo(message)
    if photo is not None:
        await delete_photo(photo, bot=message.bot)


async def retire_screen(message):
    """Called only after replacement delivery; never delete a client's upload."""
    if illustrated(message):
        if not await delete_photo(message):
            await clear_keyboard(message)
    else:
        await clear_keyboard(message)
        await remove_pair(message)


async def retire_illustrated_screen(message):
    """Legal gate can replace a screen by several ordinary messages."""
    if illustrated(message) or paired_photo(message) is not None:
        await retire_screen(message)


async def edit_view(message, text, keyboard):
    """Keep normal text edits; replace a photo with text only after delivery."""
    if illustrated(message):
        await message.answer(text, reply_markup=keyboard, parse_mode=None)
        await retire_screen(message)
        return
    try:
        await message.edit_text(text, reply_markup=keyboard, parse_mode=None)
    except TelegramBadRequest as exc:
        error = str(exc).lower()
        if 'message is not modified' not in error:
            if any(reason in error for reason in ("message can't be edited", 'message to edit not found', 'there is no text in the message to edit')):
                await message.answer(text, reply_markup=keyboard, parse_mode=None)
                if own_message(message) and getattr(message, 'reply_markup', None):
                    await clear_keyboard(message)
            else:
                raise
    await remove_pair(message)


async def deliver_illustration(message, image, text, keyboard):
    """Use a caption where possible, otherwise pair full text with its photo.

    Return False if image delivery failed, leaving the previous screen intact.
    Reply metadata lets callbacks identify a long screen's image after restart.
    """
    short = len(text.encode('utf-16-le')) // 2 <= CAPTION_LIMIT
    photo = None
    try:
        photo = await asyncio.wait_for(message.answer_photo(
            BufferedInputFile(image, filename='phoenix.jpg'),
            caption=text if short else PAIR_CAPTION,
            reply_markup=keyboard if short else None, parse_mode=None), timeout=5)
        if not short:
            await message.answer(text, reply_markup=keyboard, parse_mode=None,
                                 reply_parameters=ReplyParameters(message_id=photo.message_id))
        return True
    except MEDIA_ERRORS as exc:
        if photo is not None and own_message(photo):
            await delete_photo(photo)
        log.warning('Optional screen image not delivered: %s', type(exc).__name__)
        return False


async def show_screen(message, screen: Screen, *, edit=False, notice=None, remove_keyboard=True):
    text, keyboard = render(screen)
    if not edit and remove_keyboard:
        await message.answer(notice or 'Главное меню открыто.', reply_markup=ReplyKeyboardRemove(), parse_mode=None)
    image = screen.illustration or configured_media(screen.key)
    if image and await deliver_illustration(message, image, text, keyboard):
        if edit:
            await retire_screen(message)
        elif illustrated(message) or paired_photo(message) is not None:
            await retire_illustrated_screen(message)
        return
    if edit:
        await edit_view(message, text, keyboard)
    else:
        await message.answer(text, reply_markup=keyboard, parse_mode=None)
        await retire_illustrated_screen(message)
