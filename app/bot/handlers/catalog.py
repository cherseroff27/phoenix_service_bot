"""Telegram presentation for the read-only catalogue."""
import logging
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.keyboards import main_keyboard
from app.services import catalog
from app.services.users import get_user

logger = logging.getLogger(__name__)
router = Router(name='catalog')
router.callback_query.filter(F.data.startswith('cat:'))


def markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def button(title: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=title, callback_data=data)


def categories_keyboard(categories, page: int = 0):
    items, page, pages = catalog.paginate(categories, page)
    rows = [[button(c.name, f'cat:c:{c.id}:0')] for c in items]
    nav = []
    if page > 0:
        nav.append(button('◀ Назад', f'cat:r:{page - 1}'))
    if page + 1 < pages:
        nav.append(button('Далее ▶', f'cat:r:{page + 1}'))
    if nav:
        rows.append(nav)
    rows.append([button('🏠 Главное меню', 'cat:home')])
    return markup(rows)


async def root_view(session: AsyncSession, page: int = 0):
    categories = await catalog.list_categories(session)
    text = '📋 Каталог услуг\n\nВыберите направление:' if categories else 'Каталог пока пуст.'
    return text, categories_keyboard(categories, page)


async def open_catalog(message: Message, session_factory: async_sessionmaker[AsyncSession]):
    # The client handler has already checked registration and activity.
    async with session_factory() as session:
        text, keyboard = await root_view(session)
    await message.answer(text, reply_markup=keyboard, parse_mode=None)


async def category_view(session: AsyncSession, category_id: int, page: int):
    category = await catalog.get_category(session, category_id)
    if category is None:
        return 'Это направление больше недоступно.', markup([[button('← К направлениям', 'cat:r:0')]])
    services = await catalog.list_services(session, category_id)
    items, page, pages = catalog.paginate(services, page)
    rows = [[button(s.name, f'cat:s:{s.id}:{page}')] for s in items]
    nav = []
    if page > 0:
        nav.append(button('◀ Назад', f'cat:c:{category_id}:{page - 1}'))
    if page + 1 < pages:
        nav.append(button('Далее ▶', f'cat:c:{category_id}:{page + 1}'))
    if nav:
        rows.append(nav)
    rows.append([button('← К направлениям', 'cat:r:0')])
    rows.append([button('🏠 Главное меню', 'cat:home')])
    text = f'{category.name}\n\nВыберите услугу.\nСтраница {page + 1} из {pages}' if services else f'{category.name}\n\nПока нет доступных услуг.'
    return text, markup(rows)


async def service_view(session: AsyncSession, service_id: int, page: int):
    service = await catalog.get_service(session, service_id)
    if service is None:
        return 'Эта услуга больше недоступна.', markup([[button('← К направлениям', 'cat:r:0')]])
    rows = [[button('Оставить заявку', f'req:new:{service.id}')],
            [button('← К услугам', f'cat:c:{service.category_id}:{page}')],
            [button('← К направлениям', 'cat:r:0')],
            [button('🏠 Главное меню', 'cat:home')]]
    return catalog.service_text(service), markup(rows)


async def edit_view(message: Message, text: str, keyboard: InlineKeyboardMarkup | None):
    try:
        await message.edit_text(text, reply_markup=keyboard, parse_mode=None)
    except TelegramBadRequest as exc:
        if 'message is not modified' not in str(exc).lower():
            raise


@router.callback_query()
async def navigate(query: CallbackQuery, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    if not isinstance(query.message, Message) or query.message.chat.type != 'private':
        await query.answer('Откройте каталог в личном чате.', show_alert=True)
        return
    if await state.get_state() is not None:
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
            await edit_view(query.message, 'Каталог закрыт.', None)
            await query.message.answer('Выберите раздел в главном меню.', reply_markup=main_keyboard())
            return
        if root:
            await query.answer()
            view = await root_view(session, int(root[1]))
        elif entry and 0 < int(entry[2]) <= 2**63 - 1:
            await query.answer()
            renderer = category_view if entry[1] == 'c' else service_view
            view = await renderer(session, int(entry[2]), int(entry[3]))
        else:
            await query.answer('Кнопка устарела. Откройте каталог заново.', show_alert=True)
            return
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
