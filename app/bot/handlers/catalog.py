"""Telegram presentation for the read-only catalogue."""
import logging
from dataclasses import replace
from asyncio import to_thread
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.screens import HOME
from app.bot import catalog_screens
from app.bot.screen_renderer import edit_view, render, show_screen
from app.services import catalog, service_images
from app.services.users import get_user

logger = logging.getLogger(__name__)
router = Router(name='catalog')
router.callback_query.filter(F.data.startswith('cat:'))


# Compatibility for the request wizard and history while their screens are migrated.
def button(title: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=title, callback_data=data)


def markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def root_screen(session: AsyncSession, page: int = 0):
    return catalog_screens.category_list(await catalog.list_categories(session), page)


async def root_view(session: AsyncSession, page: int = 0):
    return render(await root_screen(session, page))


async def open_catalog(message: Message, session_factory: async_sessionmaker[AsyncSession]):
    # The client handler has already checked registration and activity.
    async with session_factory() as session:
        screen = await root_screen(session)
    await show_screen(message, screen, remove_keyboard=False)


def category_page(categories, category_id):
    return next((index // catalog.PAGE_SIZE for index, item in enumerate(categories) if item.id == category_id), 0)


async def category_view(session: AsyncSession, category_id: int, page: int):
    category = await catalog.get_category(session, category_id)
    if category is None:
        return render(catalog_screens.unavailable('category'))
    services = await catalog.list_services(session, category_id)
    root_page = category_page(await catalog.list_categories(session), category_id)
    return render(catalog_screens.service_list(category, services, page, root_page))


async def service_screen(session: AsyncSession, service_id: int, page: int):
    service = await catalog.get_service(session, service_id)
    if service is None:
        return catalog_screens.unavailable('service')
    category = await catalog.get_category(session, service.category_id)
    if category is None:
        return catalog_screens.unavailable('category')
    root_page = category_page(await catalog.list_categories(session), category.id)
    screen = catalog_screens.service_card(service, category, page, root_page)
    image = await to_thread(service_images.decode_image, getattr(service, "image_url", None))
    return replace(screen, illustration=image)


async def service_view(session: AsyncSession, service_id: int, page: int):
    return render(await service_screen(session, service_id, page))


@router.callback_query()
async def navigate(query: CallbackQuery, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    if not isinstance(query.message, Message) or query.message.chat.type != 'private' or query.message.chat.id != query.from_user.id:
        await query.answer('Откройте каталог в личном чате.', show_alert=True)
        return
    if await state.get_state() is not None or (await state.get_data()).get('legal_prompt'):
        await query.answer('Завершите или отмените текущее действие.', show_alert=True)
        return
    async with session_factory() as session:
        user = await get_user(session, query.from_user.id)
        if user is None or not user.is_active:
            await query.answer('Каталог недоступен. Используйте /start.', show_alert=True)
            return
        data = query.data or ''
        root = re.fullmatch(r'cat:r:([0-9]{1,9})', data)
        entry = re.fullmatch(r'cat:([cs]):([0-9]{1,19}):([0-9]{1,9})', data)
        if data == 'cat:home':
            await query.answer()
            await show_screen(query.message, HOME, edit=True)
            return
        if root:
            await query.answer()
            screen = await root_screen(session, int(root[1]))
        elif entry and 0 < int(entry[2]) <= 2**63 - 1:
            await query.answer()
            if entry[1] == 's':
                screen = await service_screen(session, int(entry[2]), int(entry[3]))
            else:
                view = await category_view(session, int(entry[2]), int(entry[3]))
        else:
            await query.answer('Кнопка устарела. Откройте каталог заново.', show_alert=True)
            return
    if root or (entry and entry[1] == 's'):
        await show_screen(query.message, screen, edit=True)
    else:
        await edit_view(query.message, *view)


@router.error()
async def catalog_error(event: ErrorEvent):
    logger.error('Catalogue handler failed: %s', type(event.exception).__name__)
    query = event.update.callback_query
    if query:
        try:
            await query.answer('Не удалось открыть каталог. Попробуйте снова.', show_alert=True)
        except Exception:
            if isinstance(query.message, Message) and query.message.chat.type == 'private':
                try:
                    await query.message.answer('Не удалось открыть каталог. Попробуйте снова.')
                except Exception:
                    logger.warning('Could not send catalogue error response')
    return True
