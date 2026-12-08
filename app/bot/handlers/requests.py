"""Client request wizard and private request history."""
import logging
import re
from uuid import UUID, uuid4

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.filters import StateFilter
from aiogram.types import CallbackQuery, ErrorEvent, Message

from app.bot import legal_flow, wizard_screens as ws, account_screens as account
from app.bot.handlers.catalog import service_screen, root_screen
from app.bot.screen_renderer import edit_view, show_screen, render
from app.bot.screens import HOME
from app.bot.states import RequestDraft
from app.database.models import RequestStatus
from app.services import catalog, requests, urgent_call, legal_consents as consents
from app.services.users import get_user
from app.services import request_materials

logger = logging.getLogger(__name__)
router = Router(name='requests')
router.message.filter(F.chat.type == 'private', F.from_user.id > 0)
router.callback_query.filter(F.data.startswith('req:'))


async def show_requests(message: Message, session_factory):
    async with session_factory() as session:
        text, keyboard = await history_view(session, message.from_user.id, 0)
    await message.answer(text, reply_markup=keyboard, parse_mode=None)


async def history_view(session, telegram_id, page, history=False):
    items, page, pages = await requests.list_requests(session, telegram_id, page, history=history)
    return render(account.history_screen(items, page, pages, history=history))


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
    priority = re.fullmatch(r'req:p:([a-f0-9]{32}):(urgent|normal|paid)', data)
    confirm = re.fullmatch(r'req:(ok|edit):([a-f0-9]{32})', data)
    control = re.fullmatch(r'req:(priority|cancel|back):([a-f0-9]{32})', data)
    media = re.fullmatch(r'req:(materials|materials_done|materials_remove|materials_clear):([a-f0-9]{32})', data)
    listing = re.fullmatch(r'req:l:([0-9]{1,9})(?::([ah]))?', data)
    detail = re.fullmatch(r'req:d:([0-9]{1,19}):([0-9]{1,9})(?::([ah]))?', data)
    comment = re.fullmatch(r'req:c:([0-9]{1,19}):([0-9]{1,9}):([ah])', data)
    selected = detail or comment
    if (start or repeat) and current is None and not (await state.get_data()).get('legal_prompt') and 0 < int((start or repeat)[1]) <= 2**63 - 1:
        if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
            await query.answer()
            return
        try:
            async with session_factory() as session:
                service = (await requests.repeat_service(session, query.from_user.id, int(repeat[1])) if repeat
                           else await catalog.get_service(session, int(start[1])))
                fee = await urgent_call.get_fee(session)
            if service is None:
                raise requests.RequestError('Услуга больше недоступна.')
        except requests.RequestError as exc:
            await query.answer(str(exc), show_alert=True)
            return
        key = uuid4().hex
        await state.set_data({'service_id': service.id, 'key': key, 'idempotency_key': uuid4().hex,
                              'repeat': bool(repeat), 'offered_urgent_fee': fee, 'service_name': service.name,
                              'service_price': catalog.format_price(service.price, service.price_unit)})
        await state.set_state(RequestDraft.priority)
        await query.answer()
        await edit_view(message, *render(ws.priority_screen(key, fee, service.name,
            repeat=bool(repeat), price=catalog.format_price(service.price, service.price_unit))))
        return
    draft = await state.get_data()
    if control and current in (RequestDraft.priority.state, RequestDraft.comment.state, RequestDraft.materials.state, RequestDraft.confirm.state) and draft.get('key') == control[2]:
        await query.answer()
        if control[1] == 'cancel':
            await state.clear()
            await show_screen(message, HOME, edit=True)
            return
        if control[1] == 'back':
            if current != RequestDraft.priority.state:
                return
            screen = None
            async with session_factory() as session:
                if draft.get('repeat'):
                    view = await history_view(session, query.from_user.id, 0, history=True)
                else:
                    service = await catalog.get_service(session, draft['service_id'])
                    if service is None:
                        screen = await root_screen(session)
                    else:
                        items = await catalog.list_services(session, service.category_id)
                        page = next((i // catalog.PAGE_SIZE for i, item in enumerate(items) if item.id == service.id), 0)
                        screen = await service_screen(session, service.id, page)
            await state.clear()
            if screen is not None:
                await show_screen(message, screen, edit=True)
            else:
                await edit_view(message, *view)
            return
        if current == RequestDraft.priority.state:
            return
        if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
            return
        async with session_factory() as session:
            fee = await urgent_call.get_fee(session)
        await refresh_priority(message, state, fee, changed=False)
        return
    if priority and current == RequestDraft.priority.state and draft.get('key') == priority[1]:
        if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
            await query.answer()
            return
        chosen_fee = None
        if priority[2] == 'paid':
            async with session_factory() as session:
                fee = await urgent_call.get_fee(session)
            if fee is None or fee != draft.get('offered_urgent_fee'):
                await query.answer()
                await refresh_priority(message, state, fee)
                return
            chosen_fee = fee
        chosen_priority = 'urgent' if priority[2] == 'paid' else priority[2]
        key = uuid4().hex
        await state.update_data(priority=chosen_priority, urgent_call_fee=chosen_fee, key=key)
        await query.answer()
        updated = await state.get_data()
        if updated.get('comment'):
            async with session_factory() as session:
                service = await catalog.get_service(session, updated['service_id'])
            if service is None:
                await state.clear()
                await show_screen(message, HOME, edit=True)
                await message.answer('Услуга больше недоступна. Выберите другую.')
                return
            await show_confirmation(message, state, service, updated, updated['comment'], edit=True)
        else:
            await state.set_state(RequestDraft.comment)
            await edit_view(message, *render(ws.comment_screen(key, updated)))
        return
    if media and draft.get('key') == media[2] and ((media[1] == 'materials' and current == RequestDraft.confirm.state) or (media[1] != 'materials' and current == RequestDraft.materials.state)):
        await query.answer()
        if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
            return
        items = request_materials.validate_materials(draft.get('materials', []))
        if media[1] == 'materials_done':
            async with session_factory() as session:
                service = await catalog.get_service(session, draft['service_id'])
            if service is None:
                await state.clear()
                await show_screen(message, HOME, notice='Услуга больше недоступна. Выберите другую.')
                return
            await show_confirmation(message, state, service, draft, draft['comment'], edit=True)
            return
        if media[1] == 'materials_remove':
            items = items[:-1]
        elif media[1] == 'materials_clear':
            items = []
        key = uuid4().hex
        await state.update_data(materials=items, key=key)
        await state.set_state(RequestDraft.materials)
        await edit_view(message, *render(ws.materials_screen(key, items)))
        return
    if confirm and current == RequestDraft.confirm.state and draft.get('key') == confirm[2]:
        await query.answer()
        if confirm[1] == 'edit':
            if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
                return
            key = uuid4().hex
            await state.update_data(key=key)
            await state.set_state(RequestDraft.comment)
            await edit_view(message, *render(ws.comment_screen(key, draft, editing=True)))
            return
        try:
            async with session_factory.begin() as session:
                if not await consents.eligible(session, query.from_user.id, protect_write=True):
                    raise requests.RequestError('Необходимо подтвердить актуальные документы.')
                request = await requests.create_request(session, telegram_id=query.from_user.id,
                    service_id=draft['service_id'], priority=draft['priority'],
                    comment=draft['comment'], idempotency_key=UUID(hex=draft['idempotency_key']),
                    expected_catalog=draft['catalog_snapshot'],
                    urgent_call_fee=draft.get('urgent_call_fee'), materials=draft.get('materials', []))
                status = await session.get(RequestStatus, request.status_code)
                number, name = requests.request_number(request.id), status.name
        except requests.UrgentCallChanged:
            if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
                return
            async with session_factory() as session:
                fee = await urgent_call.get_fee(session)
            await refresh_priority(message, state, fee)
            return
        except requests.CatalogChanged:
            # Transaction rolled back; require a fresh confirmation for the new offer.
            if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
                return
            async with session_factory() as session:
                service = await catalog.get_service(session, draft['service_id'])
            if service is None:
                await state.clear()
                await show_screen(message, HOME, notice='Услуга больше недоступна. Выберите другую.')
                return
            await message.answer('Условия услуги изменились. Проверьте обновлённую заявку.')
            await show_confirmation(message, state, service, draft, draft['comment'], edit=True)
            return
        except requests.RequestError as exc:
            await state.clear()
            if not await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='order'):
                return
            await show_screen(message, HOME, notice=str(exc))
            return
        # Commit succeeded. Invalidate the draft before any network call; the
        # order is already persisted and can always be found in history.
        await state.clear()
        await show_screen(message, ws.success_screen(number, name), edit=True)
        return
    if current is None and not draft.get('legal_prompt'):
        if data == 'req:home':
            await query.answer()
            await show_screen(message, HOME, edit=True)
            return
        if listing or (selected and 0 < int(selected[1]) <= 2**63 - 1):
            await query.answer()
            async with session_factory() as session:
                if listing:
                    view = await history_view(session, query.from_user.id, int(listing[1]), history=listing[2] == 'h')
                else:
                    row = await requests.get_request(session, query.from_user.id, int(selected[1]))
                    page, history = int(selected[2]), selected[3] == 'h'
                    if row is None:
                        screen = account.unavailable(page, history)
                    elif comment:
                        screen = account.comment_screen(row[0], page, history)
                    else:
                        status = await session.get(RequestStatus, row[0].status_code)
                        screen = account.detail_screen(*row, page, history, terminal=bool(status and status.is_terminal))
                    view = render(screen)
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
        await show_screen(message, HOME, notice='Услуга больше недоступна. Выберите другую.')
        return
    await show_confirmation(message, state, service, draft, comment)


@router.message(RequestDraft.materials)
async def receive_material(message: Message, state: FSMContext, session_factory):
    if not await active_user(session_factory, message.from_user.id):
        await state.clear()
        await message.answer('Профиль недоступен. Используйте /start.')
        return
    if not await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='order'):
        return
    draft = await state.get_data()
    try:
        item = request_materials.from_message(message)
        items = request_materials.validate_materials([*draft.get('materials', []), item])
    except request_materials.MaterialError as exc:
        await message.answer(str(exc))
        return
    key = uuid4().hex
    await state.update_data(materials=items, key=key)
    text, keyboard = render(ws.materials_screen(key, items))
    await message.answer(text, reply_markup=keyboard, parse_mode=None)


async def refresh_priority(message, state, fee, *, changed=True):
    key = uuid4().hex
    draft = await state.get_data()
    await state.update_data(key=key, offered_urgent_fee=fee, urgent_call_fee=None, priority=None)
    await state.set_state(RequestDraft.priority)
    notice = 'Стоимость или доступность внеочередного вызова изменилась. Выберите заново.' if changed else ''
    await edit_view(message, *render(ws.priority_screen(key, fee, draft.get('service_name', ''),
        repeat=draft.get('repeat', False), price=draft.get('service_price', ''), notice=notice)))


async def show_confirmation(message, state, service, draft, comment, *, edit=False):
    key = uuid4().hex
    screen = ws.confirmation_screen(key, service, draft, comment)
    await state.update_data(comment=comment, key=key, catalog_snapshot=requests.catalog_snapshot(service),
                            service_name=service.name, service_price=catalog.format_price(service.price, service.price_unit))
    await state.set_state(RequestDraft.confirm)
    if ws.comment_separate(screen):
        # A separate full comment, then a new confirmation below it.
        if edit:
            await edit_view(message, 'Обновлены условия заявки.', None)
        await message.answer('Комментарий:\n' + comment, parse_mode=None)
        edit = False
    if edit:
        await edit_view(message, *render(screen))
    else:
        text, keyboard = render(screen)
        await message.answer(text, reply_markup=keyboard, parse_mode=None)


@router.message(RequestDraft.comment)
async def comment_retry(message: Message):
    await message.answer('Пожалуйста, опишите задачу обычным текстом.')


@router.message(StateFilter(RequestDraft.priority, RequestDraft.confirm))
async def unused(message: Message):
    await message.answer('Используйте кнопки под сообщением или команду /cancel.')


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
