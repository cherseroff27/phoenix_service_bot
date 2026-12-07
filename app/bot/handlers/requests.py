"""Client request wizard and private request history."""
import logging
import re
from uuid import UUID, uuid4

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.filters import StateFilter
from aiogram.types import CallbackQuery, ErrorEvent, Message

from app.bot import keyboards as kb, legal_flow
from app.bot.handlers.catalog import button, edit_view, markup
from app.bot.states import RequestDraft
from app.database.models import RequestStatus
from app.services import catalog, requests, legal_consents as consents
from app.services.users import get_user

logger = logging.getLogger(__name__)
router = Router(name='requests')
router.message.filter(F.chat.type == 'private', F.from_user.id > 0)
router.callback_query.filter(F.data.startswith('req:'))


def priority_keyboard(key):
    return markup([[button('🔴 Срочно', f'req:p:{key}:urgent')],
                   [button('🟢 Планово', f'req:p:{key}:normal')]])


async def show_requests(message: Message, session_factory):
    async with session_factory() as session:
        text, keyboard = await history_view(session, message.from_user.id, 0)
    await message.answer(text, reply_markup=keyboard, parse_mode=None)


async def history_view(session, telegram_id, page, history=False):
    items, page, pages = await requests.list_requests(session, telegram_id, page, history=history)
    section = 'h' if history else 'a'
    rows = [[button(f'№ {requests.request_number(r.id)} · {name}', f'req:d:{r.id}:{page}:{section}')]
            for r, name in items]
    lines = ['📁 История заявок' if history else '📦 Активные заявки', '']
    for r, name in items:
        lines.append(f'{requests.request_number(r.id)} — {r.service_name_snapshot}\n{name} · {requests.local_date(r.created_at)}\n')
    if not items:
        lines.append('В истории пока нет заявок.' if history else 'У вас нет активных заявок. Выберите услугу в каталоге.')
    else:
        lines.append(f'Страница {page + 1} из {pages}')
    nav = []
    if page > 0:
        nav.append(button('◀ Назад', f'req:l:{page - 1}:{section}'))
    if page + 1 < pages:
        nav.append(button('Далее ▶', f'req:l:{page + 1}:{section}'))
    if nav:
        rows.append(nav)
    rows.append([button('📦 Активные' if history else '📁 История', f'req:l:0:{"a" if history else "h"}')])
    rows.append([button('🏠 Главное меню', 'req:home')])
    return '\n'.join(lines), markup(rows)


async def active_user(session_factory, telegram_id):
    async with session_factory() as session:
        user = await get_user(session, telegram_id)
        return user is not None and user.is_active


@router.callback_query()
async def request_callback(query: CallbackQuery, state: FSMContext, session_factory):
    message = query.message
    if not isinstance(message, Message) or message.chat.type != 'private' or message.chat.id != query.from_user.id:
        await query.answer('Доступно только в личном чате.', show_alert=True)
        return
    if not await active_user(session_factory, query.from_user.id):
        await query.answer('Профиль недоступен. Используйте /start.', show_alert=True)
        return
    data = query.data or ''
    current = await state.get_state()
    start = re.fullmatch(r'req:new:([0-9]{1,19})', data)
    repeat = re.fullmatch(r'req:repeat:([0-9]{1,19})', data)
    priority = re.fullmatch(r'req:p:([a-f0-9]{32}):(urgent|normal)', data)
    confirm = re.fullmatch(r'req:(ok|edit):([a-f0-9]{32})', data)
    listing = re.fullmatch(r'req:l:([0-9]{1,9})(?::([ah]))?', data)
    detail = re.fullmatch(r'req:d:([0-9]{1,19}):([0-9]{1,9})(?::([ah]))?', data)
    if (start or repeat) and current is None and 0 < int((start or repeat)[1]) <= 2**63 - 1:
        if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
            await query.answer()
            return
        try:
            async with session_factory() as session:
                service = (await requests.repeat_service(session, query.from_user.id, int(repeat[1])) if repeat
                           else await catalog.get_service(session, int(start[1])))
            if service is None:
                raise requests.RequestError('Услуга больше недоступна.')
        except requests.RequestError as exc:
            await query.answer(str(exc), show_alert=True)
            return
        key = uuid4().hex
        await state.set_data({'service_id': service.id, 'key': key, 'idempotency_key': uuid4().hex,
                              'repeat': bool(repeat)})
        await state.set_state(RequestDraft.priority)
        await query.answer()
        prefix = (f'🔁 Повторный заказ\n\n{service.name}\nСтоимость по каталогу: {catalog.format_price(service.price, service.price_unit)}\n'
                  'Это новая заявка. Уточните задачу и время заново.' if repeat else service.name)
        await message.answer(f'{prefix}\n\nВыберите приоритет:\n🔴 Срочно — приоритетная обработка, без гарантии немедленного выезда.\n🟢 Планово — согласуем удобное время.',
                             reply_markup=kb.keyboard([kb.CANCEL]), parse_mode=None)
        await message.answer('Приоритет заявки:', reply_markup=priority_keyboard(key))
        return
    draft = await state.get_data()
    if priority and current == RequestDraft.priority.state and draft.get('key') == priority[1]:
        if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
            await query.answer()
            return
        await state.update_data(priority=priority[2])
        await state.set_state(RequestDraft.comment)
        await query.answer()
        await edit_view(message, f'Приоритет: {requests.PRIORITY_NAMES[priority[2]]}', None)
        await message.answer('Опишите задачу и пожелания по времени. Адрес и итоговую стоимость диспетчер уточнит при связи с вами.', reply_markup=kb.keyboard([kb.CANCEL]))
        return
    if confirm and current == RequestDraft.confirm.state and draft.get('key') == confirm[2]:
        await query.answer()
        if confirm[1] == 'edit':
            if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
                return
            await state.set_state(RequestDraft.comment)
            await edit_view(message, 'Укажите новый комментарий.', None)
            await message.answer('Опишите задачу:', reply_markup=kb.keyboard([kb.CANCEL]))
            return
        try:
            async with session_factory.begin() as session:
                if not await consents.eligible(session, query.from_user.id, protect_write=True):
                    raise requests.RequestError('Необходимо подтвердить актуальные документы.')
                request = await requests.create_request(session, telegram_id=query.from_user.id,
                    service_id=draft['service_id'], priority=draft['priority'],
                    comment=draft['comment'], idempotency_key=UUID(hex=draft['idempotency_key']),
                    expected_catalog=draft['catalog_snapshot'] if draft.get('repeat') else None)
                status = await session.get(RequestStatus, request.status_code)
                number, name = requests.request_number(request.id), status.name
        except requests.CatalogChanged:
            # Transaction rolled back; require a fresh confirmation for the new offer.
            if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
                return
            async with session_factory() as session:
                service = await catalog.get_service(session, draft['service_id'])
            if service is None:
                await state.clear()
                await message.answer('Услуга больше недоступна.', reply_markup=kb.main_keyboard())
                return
            await message.answer('Условия услуги изменились. Проверьте обновлённую заявку.')
            await show_confirmation(message, state, service, draft, draft['comment'])
            return
        except requests.RequestError as exc:
            await state.clear()
            if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
                return
            await message.answer(str(exc), reply_markup=kb.main_keyboard())
            return
        # Commit before confirmation; retry uses the same key if sending fails.
        await message.answer(f'✅ Заявка № {number} оформлена!\n\nСтатус: {name}\nДиспетчер свяжется с вами для уточнения деталей.\n\nОтслеживайте статус в разделе «Мои заявки».', reply_markup=kb.main_keyboard())
        await state.clear()
        try:
            await message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        return
    if current is None:
        if data == 'req:home':
            await query.answer()
            await edit_view(message, 'Раздел заявок закрыт.', None)
            await message.answer('Выберите раздел в главном меню.', reply_markup=kb.main_keyboard())
            return
        if listing or (detail and 0 < int(detail[1]) <= 2**63 - 1):
            await query.answer()
            async with session_factory() as session:
                if listing:
                    view = await history_view(session, query.from_user.id, int(listing[1]), history=listing[2] == 'h')
                else:
                    row = await requests.get_request(session, query.from_user.id, int(detail[1]))
                    if row is None:
                        view = ('Заявка не найдена или недоступна.', markup([[button('← К заявкам', 'req:l:0')]]))
                    else:
                        status = await session.get(RequestStatus, row[0].status_code)
                        buttons = []
                        if status is not None and status.is_terminal:
                            buttons.append([button('🔁 Повторить заказ', f'req:repeat:{row[0].id}')])
                        buttons.extend([[button('← К заявкам', f'req:l:{detail[2]}:{detail[3] or "a"}')], [button('🏠 Главное меню', 'req:home')]])
                        view = (requests.request_text(*row), markup(buttons))
            await edit_view(message, *view)
            return
    await query.answer('Кнопка устарела или действие уже выполняется. Используйте /cancel или /start.', show_alert=True)


@router.message(RequestDraft.comment, F.text)
async def receive_comment(message: Message, state: FSMContext, session_factory):
    if not await active_user(session_factory, message.from_user.id):
        await state.clear()
        await message.answer('Профиль недоступен. Используйте /start.')
        return
    if not await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='order'):
        return
    try:
        comment = requests.validate_comment(message.text)
    except requests.RequestError as exc:
        await message.answer(str(exc))
        return
    draft = await state.get_data()
    # Re-check availability and display current catalogue information.
    async with session_factory() as session:
        service = await catalog.get_service(session, draft['service_id'])
    if service is None:
        await state.clear()
        await message.answer('Услуга больше недоступна.', reply_markup=kb.main_keyboard())
        return
    await show_confirmation(message, state, service, draft, comment)


async def show_confirmation(message, state, service, draft, comment):
    # New key invalidates any previous confirmation buttons after an edit.
    key = uuid4().hex
    await state.update_data(comment=comment, key=key, catalog_snapshot=requests.catalog_snapshot(service))
    await state.set_state(RequestDraft.confirm)
    text = (f'Проверьте заявку:\n\nУслуга: {service.name}\nПриоритет: {requests.PRIORITY_NAMES[draft["priority"]]}\n'
            f'Стоимость по каталогу: {catalog.format_price(service.price, service.price_unit)}\n'
            f'Итоговую стоимость согласует диспетчер.\n\nКомментарий:\n{comment}')
    await message.answer(text, reply_markup=markup([[button('✅ Подтвердить заявку', f'req:ok:{key}')],
                                                     [button('✏️ Изменить комментарий', f'req:edit:{key}')]]), parse_mode=None)


@router.message(RequestDraft.comment)
async def comment_retry(message: Message):
    await message.answer('Пожалуйста, опишите задачу обычным текстом.')


@router.message(StateFilter(RequestDraft.priority, RequestDraft.confirm))
async def unused(message: Message):
    await message.answer('Используйте кнопки под сообщением или нажмите «Отмена».')


@router.error()
async def request_error(event: ErrorEvent):
    logger.error('Request handler failed: %s', type(event.exception).__name__)
    query = event.update.callback_query
    message = event.update.message or (query.message if query else None)
    if query:
        try:
            await query.answer()
        except Exception:
            pass
    if isinstance(message, Message) and message.chat.type == 'private':
        try:
            await message.answer('Не удалось выполнить действие. Повторите попытку или проверьте раздел «Мои заявки» после /start.')
        except Exception:
            logger.warning('Could not send request error response')
    return True
