import logging
import re
from dataclasses import replace
from uuid import uuid4

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, Message, ReplyKeyboardRemove
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import keyboards as kb, legal_flow, wizard_screens as ws
from app.bot.states import Registration
from app.bot.handlers.catalog import open_catalog, root_screen
from app.bot.handlers.requests import show_requests, history_view
from app.bot import screens, legal_screens
from app.bot.screen_renderer import edit_view, show_screen, render
from app.services import legal, legal_consents as consents
from app.services.users import get_user, save_profile, validate_contact, validate_full_name, validate_phone

logger = logging.getLogger(__name__)
router = Router(name='client')
router.message.filter(F.chat.type == 'private', F.from_user.id > 0)

async def show_main(message: Message) -> None:
    await show_screen(message, screens.HOME)


async def begin_registration(message: Message, state: FSMContext, *, editing: bool = False) -> None:
    await state.clear()
    await state.update_data(editing=editing)
    await registration_step(message, state, 'name', remove_keyboard=True)


async def begin_profile_edit(message, state, session_factory, telegram_id, *, edit=False):
    async with session_factory() as session:
        user = await get_user(session, telegram_id)
        if user is None or not user.is_active:
            await message.answer('Профиль недоступен. Используйте /start.')
            return
        values = dict(editing=True, full_name=user.full_name, phone=user.phone, phone_source=user.phone_source)
    await state.clear()
    await state.update_data(**values)
    await registration_step(message, state, 'confirm', edit=edit, remove_keyboard=not edit)


async def registration_step(message, state, step, *, edit=False, remove_keyboard=False):
    key = uuid4().hex
    data = await state.get_data()
    screen = ws.profile_screen(step, key, data)
    await state.update_data(reg_key=key)
    await state.set_state({'name': Registration.full_name, 'phone': Registration.phone, 'confirm': Registration.confirm}[step])
    if remove_keyboard:
        await message.answer('Проверьте данные ниже.' if step == 'confirm' else 'Продолжите заполнение.', reply_markup=ReplyKeyboardRemove())
    if edit:
        await edit_view(message, *render(screen))
    else:
        text, keyboard = render(screen)
        await message.answer(text, reply_markup=keyboard, parse_mode=None)
    if step == 'phone':
        await message.answer('Можно ввести номер вручную или поделиться своим контактом:', reply_markup=kb.phone_keyboard())


@router.callback_query(F.data.startswith('reg:'))
async def registration_callback(query: CallbackQuery, state: FSMContext, session_factory):
    message = query.message
    if not isinstance(message, Message) or message.chat.type != 'private' or message.chat.id != query.from_user.id:
        await query.answer('Доступно только в личном чате.', show_alert=True)
        return
    match = re.fullmatch(r'reg:(name|phone|save|stop):([a-f0-9]{32})', query.data or '')
    data = await state.get_data()
    current = await state.get_state()
    allowed = {Registration.full_name.state: {'stop'}, Registration.phone.state: {'name', 'stop'},
               Registration.confirm.state: {'name', 'phone', 'save', 'stop'}}
    if not match or match[2] != data.get('reg_key') or match[1] not in allowed.get(current, set()):
        await query.answer('Кнопка устарела. Используйте актуальный экран или /start.', show_alert=True)
        return
    await query.answer()
    telegram_id = query.from_user.id
    if match[1] == 'stop':
        await state.clear()
        async with session_factory() as session:
            user = await get_user(session, telegram_id)
        # Contact request keyboards cannot be removed through edit_message_text.
        if current == Registration.phone.state:
            await message.answer('Действие отменено.', reply_markup=ReplyKeyboardRemove())
        if user is not None and user.is_active:
            await show_screen(message, screens.HOME, edit=True)
        else:
            await edit_view(message, 'Действие отменено. Для начала используйте /start.', None)
        return
    if not await legal_flow.require(message, state, session_factory, telegram_id, continuation='edit' if data.get('editing') else 'register'):
        return
    if match[1] == 'save':
        await finish(message, state, session_factory, data['phone'], data['phone_source'], telegram_id=telegram_id, edit=True)
    else:
        await registration_step(message, state, match[1], edit=True, remove_keyboard=current == Registration.phone.state)


async def current_user(message: Message, session_factory: async_sessionmaker[AsyncSession]):
    async with session_factory() as session:
        return await get_user(session, message.from_user.id)


@router.message(CommandStart())
@router.message(Command('menu'))
@router.message(F.text == kb.BACK)
async def start(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    await state.clear()
    user = await current_user(message, session_factory)
    if user is None:
        if await legal_flow.require(message, state, session_factory, message.from_user.id, continuation="register"):
            await begin_registration(message, state)
    elif not user.is_active:
        await message.answer('Доступ к профилю ограничен. Обратитесь в диспетчерскую.', reply_markup=ReplyKeyboardRemove())
    else:
        await show_main(message)


@router.message(Command('cancel'))
@router.message(F.text == kb.CANCEL)
async def cancel(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    await state.clear()
    user = await current_user(message, session_factory)
    if user is not None and user.is_active:
        await show_main(message)
    else:
        await message.answer('Действие отменено. Для начала используйте /start.', reply_markup=ReplyKeyboardRemove())


@router.callback_query(F.data.startswith('nav:'))
async def navigate_screen(query: CallbackQuery, state: FSMContext, session_factory):
    message = query.message
    if not isinstance(message, Message) or message.chat.type != 'private' or message.chat.id != query.from_user.id:
        await query.answer('Доступно только в личном чате.', show_alert=True)
        return
    try:
        action = screens.Navigation(query.data)
    except ValueError:
        await query.answer('Кнопка устарела. Используйте /start.', show_alert=True)
        return
    if await state.get_state() is not None or (await state.get_data()).get('legal_prompt'):
        await query.answer('Завершите или отмените текущее действие (/cancel).', show_alert=True)
        return
    async with session_factory() as session:
        user = await get_user(session, query.from_user.id)
        if user is None or not user.is_active:
            await query.answer('Профиль недоступен. Используйте /start.', show_alert=True)
            return
        if action == screens.Navigation.CATALOG:
            screen = await root_screen(session)
        elif action == screens.Navigation.REQUESTS:
            view = await history_view(session, query.from_user.id, 0)
        elif action == screens.Navigation.PROFILE:
            screen = screens.profile_screen(user.full_name, user.phone)
    await query.answer()
    if action == screens.Navigation.HOME:
        await show_screen(message, screens.HOME, edit=True)
    elif action == screens.Navigation.REQUESTS:
        await edit_view(message, *view)
    elif action in (screens.Navigation.CATALOG, screens.Navigation.PROFILE):
        await show_screen(message, screen, edit=True)
    elif action == screens.Navigation.CONTACT:
        await show_screen(message, screens.CONTACT, edit=True)
    elif action == screens.Navigation.LEGAL:
        await legal_flow.show_menu(message, state, session_factory, query.from_user.id, edit=True)
    elif action == screens.Navigation.EDIT_PROFILE:
        if await legal_flow.require(message, state, session_factory, query.from_user.id, continuation='edit'):
            await begin_profile_edit(message, state, session_factory, query.from_user.id, edit=True)


@router.message(Command('staff_link'))
async def staff_link(message: Message):
    from app.config import get_settings
    from app.services.notification_links import make_link_code

    secret = get_settings().web_secret_key.get_secret_value()
    try:
        code = make_link_code(secret, message.from_user.id, message.bot.id)
    except ValueError:
        await message.answer('Привязка сотрудников пока не настроена.')
        return
    await message.answer('Код привязки Telegram для сотрудника (действует 10 минут):\n\n'
        + code + '\n\nПередайте код лично администратору. Не публикуйте его.')


@router.message(Command('legal'))
@router.message(F.text == kb.LEGAL)
async def legal_menu(message: Message, state: FSMContext, session_factory):
    prompt = (await state.get_data()).get('legal_prompt')
    if await state.get_state() is not None or (prompt and prompt.get('continuation') != 'menu'):
        await message.answer('Сначала завершите или отмените текущее действие (/cancel).')
        return
    await legal_flow.show_menu(message, state, session_factory, message.from_user.id)


async def legal_navigation_allowed(query, state, *, allow_optional_prompt=False):
    if not isinstance(query.message, Message) or query.message.chat.type != 'private' or query.message.chat.id != query.from_user.id:
        await query.answer('Документы доступны в личном чате.', show_alert=True)
        return False
    prompt = (await state.get_data()).get('legal_prompt')
    if await state.get_state() is not None or (prompt and not (allow_optional_prompt and prompt.get('continuation') == 'menu')):
        await query.answer('Завершите или отмените текущее действие (/cancel).', show_alert=True)
        return False
    return True


@router.callback_query(F.data == 'legal:menu')
@router.callback_query(F.data.startswith('legal:back:'))
async def legal_back(query: CallbackQuery, state: FSMContext, session_factory):
    back = query.data.startswith('legal:back:')
    if not await legal_navigation_allowed(query, state, allow_optional_prompt=back):
        return
    if back:
        prompt = (await state.get_data()).get('legal_prompt')
        if not prompt or prompt.get('continuation') != 'menu' or query.data != 'legal:back:' + prompt['nonce']:
            await query.answer('Кнопка устарела. Используйте /legal.', show_alert=True)
            return
    await query.answer()
    await legal_flow.show_menu(query.message, state, session_factory, query.from_user.id, edit=True)


@router.callback_query(F.data.startswith('legal:view:'))
@router.callback_query(F.data == 'legal:withdraw')
async def legal_document(query: CallbackQuery, state: FSMContext, session_factory):
    if not await legal_navigation_allowed(query, state):
        return
    withdraw = query.data == 'legal:withdraw'
    kind = 'consent' if withdraw else query.data.removeprefix('legal:view:')
    if kind not in legal.KINDS:
        await query.answer('Документ не найден.')
        return
    await query.answer()
    async with session_factory() as session:
        version = await (consents.active_consent(session, query.from_user.id) if withdraw else legal.current_version(session, kind))
        if version is None:
            await edit_view(query.message, *render(legal_screens.unavailable_screen()))
            return
    await legal_flow.present(query.message, state, version, withdraw=withdraw)


@router.callback_query(F.data == 'legal:status')
async def legal_status(query: CallbackQuery, state: FSMContext, session_factory):
    if not await legal_navigation_allowed(query, state):
        return
    await query.answer()
    async with session_factory() as session:
        content = await legal_flow.status_text(session, query.from_user.id)
        user = await get_user(session, query.from_user.id)
    await edit_view(query.message, *render(legal_screens.status_screen(content, registered=bool(user and user.is_active))))


@router.callback_query(F.data.startswith('legal:act:'))
async def legal_decision(query: CallbackQuery, state: FSMContext, session_factory):
    if not isinstance(query.message, Message) or query.message.chat.type != 'private' or query.message.chat.id != query.from_user.id:
        await query.answer('Доступно только в личном чате.')
        return
    parts = query.data.split(':')
    prompt = (await state.get_data()).get('legal_prompt')
    if (await state.get_state() is not None or len(parts) != 4 or not prompt or
            parts[2] != prompt['nonce'] or parts[3] not in prompt['actions']):
        await query.answer('Кнопка устарела. Откройте /legal или /start.', show_alert=True)
        return
    action = parts[3]
    await query.answer()
    try:
        async with session_factory.begin() as session:
            await consents.record(session, query.from_user.id, prompt['version_id'], action,
                                  'tg:' + query.id)
    except legal.LegalError as exc:
        await state.clear()
        await legal_flow.show_menu(query.message, state, session_factory, query.from_user.id, edit=True, notice=str(exc))
        return
    await state.clear()
    if action == 'withdraw':
        await legal_flow.show_menu(query.message, state, session_factory, query.from_user.id, edit=True, notice='Отзыв зафиксирован. Обработка данных на иных законных основаниях может продолжаться. По вопросам удаления данных обратитесь к оператору.')
        return
    if action == 'decline':
        text = ('Отказ зафиксирован. Он не препятствует оформлению заявки. Если вы ранее предоставляли согласие, для его отзыва используйте /legal.'
                if prompt['kind'] == 'consent' else
                'Отказ зафиксирован. Вы можете вернуться к документам через /legal. Ранее созданные заявки доступны через /menu.')
        await legal_flow.show_menu(query.message, state, session_factory, query.from_user.id, edit=True, notice=text)
        return
    if prompt['continuation'] == 'menu':
        await legal_flow.show_menu(query.message, state, session_factory, query.from_user.id, edit=True, notice='Подтверждение сохранено.')
        return
    await query.message.answer('Подтверждение сохранено.')
    if prompt['continuation'] == 'register':
        if await legal_flow.require(query.message, state, session_factory, query.from_user.id, continuation='register'):
            async with session_factory() as session:
                user = await get_user(session, query.from_user.id)
            if user is None:
                await begin_registration(query.message, state)
            elif user.is_active:
                await show_main(query.message)
    elif prompt['continuation'] == 'order':
        if await legal_flow.require(query.message, state, session_factory, query.from_user.id, continuation='order'):
            await show_screen(query.message, screens.HOME, notice='Документы подтверждены. Повторно выберите услугу в каталоге или вернитесь к заказу в истории заявок.')
    elif prompt['continuation'] == 'edit':
        if await legal_flow.require(query.message, state, session_factory, query.from_user.id, continuation='edit'):
            await begin_profile_edit(query.message, state, session_factory, query.from_user.id)


@router.message(Registration.full_name, F.text)
async def receive_name(message: Message, state: FSMContext, session_factory):
    data = await state.get_data()
    if not await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='edit' if data.get('editing') else 'register'):
        return
    try:
        name = validate_full_name(message.text)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(full_name=name)
    if data.get('phone') and data.get('phone_source'):
        await registration_step(message, state, 'confirm')
    else:
        await registration_step(message, state, 'phone')


@router.message(Registration.full_name)
async def name_retry(message: Message):
    await message.answer('Пожалуйста, отправьте ФИО обычным текстом.')


async def finish(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession], phone: str, source: str, *, telegram_id: int | None = None, edit=False):
    telegram_id = message.from_user.id if telegram_id is None else telegram_id
    data = await state.get_data()
    if not data.get('full_name'):
        if await legal_flow.require(message, state, session_factory, telegram_id, continuation='edit' if data.get('editing') else 'register'):
            await begin_registration(message, state, editing=bool(data.get('editing')))
        return
    async with session_factory.begin() as session:
        allowed = await consents.eligible(session, telegram_id, protect_write=True)
        if allowed:
            user = await save_profile(session, telegram_id=telegram_id,
                                  full_name=data['full_name'], phone=phone,
                                  phone_source=source, editing=bool(data.get('editing')))
            active = user is not None and user.is_active
    if not allowed:
        await state.clear()
        if await legal_flow.require(message, state, session_factory, telegram_id, continuation='edit' if data.get('editing') else 'register'):
            await begin_registration(message, state, editing=bool(data.get('editing')))
        return
    await state.clear()
    if not active:
        await message.answer('Профиль недоступен. Обратитесь в диспетчерскую.', reply_markup=ReplyKeyboardRemove())
        return
    notice = '✅ Профиль обновлён!' if data.get('editing') else '✅ Регистрация завершена!'
    if edit:
        await show_screen(message, replace(screens.HOME, text=notice + '\n\n' + screens.HOME.text), edit=True)
    else:
        await show_screen(message, screens.HOME, notice=notice)


async def review_profile(message, state, session_factory, phone, source):
    data = await state.get_data()
    if not await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='edit' if data.get('editing') else 'register'):
        return
    if not data.get('full_name'):
        await begin_registration(message, state, editing=bool(data.get('editing')))
        return
    await state.update_data(phone=phone, phone_source=source)
    await registration_step(message, state, 'confirm', remove_keyboard=True)


@router.message(Registration.phone, F.contact)
async def receive_contact(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    try:
        phone = validate_contact(message.contact.phone_number, message.contact.user_id, message.from_user.id)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await review_profile(message, state, session_factory, phone, 'telegram_contact')


@router.message(Registration.phone, F.text)
async def receive_phone(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    try:
        phone = validate_phone(message.text)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await review_profile(message, state, session_factory, phone, 'manual')


@router.message(Registration.phone)
async def phone_retry(message: Message):
    await message.answer('Отправьте контакт или введите номер обычным текстом.')


@router.message(Registration.confirm)
async def confirmation_retry(message: Message):
    await message.answer('Проверьте данные и используйте кнопки под сообщением или /cancel.')


@router.message(StateFilter(None), F.text.in_({kb.PROFILE, kb.EDIT, kb.CATALOG, kb.REQUESTS, kb.CONTACT}))
async def menu_action(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    user = await current_user(message, session_factory)
    if user is None:
        if await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='register'):
            await begin_registration(message, state)
        return
    if not user.is_active:
        await message.answer('Доступ ограничен.', reply_markup=ReplyKeyboardRemove())
        return
    if message.text == kb.PROFILE:
        await show_screen(message, screens.profile_screen(user.full_name, user.phone), notice='Профиль открыт.')
    elif message.text == kb.EDIT:
        if await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='edit'):
            await begin_profile_edit(message, state, session_factory, message.from_user.id)
    elif message.text == kb.CATALOG:
        await open_catalog(message, session_factory)
    elif message.text == kb.REQUESTS:
        await show_requests(message, session_factory)
    else:
        await show_screen(message, screens.CONTACT, notice='Контакты открыты.')


@router.message(StateFilter(None))
async def fallback(message: Message):
    await message.answer('Для начала или возврата в меню используйте /start.')


@router.error()
async def handle_error(event: ErrorEvent):
    # Avoid logging updates, exception messages or SQL parameters containing PII.
    logger.error('Client handler failed: %s', type(event.exception).__name__)
    query = event.update.callback_query
    message = event.update.message or (query.message if query else None)
    if query:
        try:
            await query.answer('Не удалось выполнить действие. Попробуйте снова.', show_alert=True)
        except Exception:
            pass
    if isinstance(message, Message) and message.chat.type == 'private':
        try:
            await message.answer('Временно не удалось выполнить действие. Повторите попытку или используйте /start.')
        except Exception:
            logger.warning('Could not send error response')
    return True
