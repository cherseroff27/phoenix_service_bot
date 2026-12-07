import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, Message, ReplyKeyboardRemove
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import keyboards as kb, legal_flow
from app.bot.states import Registration
from app.bot.handlers.catalog import open_catalog
from app.bot.handlers.requests import show_requests
from app.services import legal, legal_consents as consents
from app.services.users import get_user, save_profile, validate_contact, validate_full_name, validate_phone

logger = logging.getLogger(__name__)
router = Router(name='client')
router.message.filter(F.chat.type == 'private', F.from_user.id > 0)

WELCOME = (
    '🔥 Добро пожаловать в сервис «Феникс»!\n\n'
    'Помогаем с бытовыми задачами для дома и бизнеса в Мелитополе: '
    'уборка, обслуживание территории, сантехника, электрика и ремонт техники.\n\n'
    'Для оформления заявок понадобятся ваши имя и телефон. '
    'Эти данные используются для обработки обращений и связи с вами. '
    'Они сохраняются в системе и передаются уполномоченным сотрудникам.\n\n'
    'Для начала укажите фамилию, имя и отчество (при наличии). '
    'Если не хотите продолжать, нажмите «Отмена».'
)


async def show_main(message: Message) -> None:
    await message.answer('Чем можем вам помочь? Выберите раздел.', reply_markup=kb.main_keyboard())


async def begin_registration(message: Message, state: FSMContext, *, editing: bool = False) -> None:
    await state.clear()
    await state.update_data(editing=editing)
    await state.set_state(Registration.full_name)
    await message.answer('Введите новые ФИО.' if editing else WELCOME,
                         reply_markup=kb.keyboard([kb.CANCEL]))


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
    if await state.get_state() is not None:
        await message.answer('Сначала завершите или отмените текущее действие (/cancel).')
        return
    await legal_flow.show_menu(message, state, session_factory, message.from_user.id)


@router.callback_query(F.data.startswith('legal:view:'))
@router.callback_query(F.data == 'legal:withdraw')
async def legal_document(query: CallbackQuery, state: FSMContext, session_factory):
    if not isinstance(query.message, Message) or query.message.chat.type != 'private' or query.message.chat.id != query.from_user.id:
        await query.answer('Документы доступны в личном чате.')
        return
    if await state.get_state() is not None:
        await query.answer('Завершите или отмените текущее действие.', show_alert=True)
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
            await query.message.answer('Документ или действующее согласие не найдено.')
            return
    await legal_flow.present(query.message, state, version, withdraw=withdraw)


@router.callback_query(F.data == 'legal:status')
async def legal_status(query: CallbackQuery, state: FSMContext, session_factory):
    if not isinstance(query.message, Message) or query.message.chat.type != 'private' or query.message.chat.id != query.from_user.id:
        await query.answer('Доступно только в личном чате.')
        return
    await query.answer()
    async with session_factory() as session:
        content = await legal_flow.status_text(session, query.from_user.id)
    await query.message.answer(content, parse_mode=None)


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
        await query.message.answer(str(exc))
        return
    await state.clear()
    if action == 'withdraw':
        await query.message.answer('Отзыв зафиксирован. Обработка данных на иных законных основаниях может продолжаться. По вопросам удаления данных обратитесь к оператору.')
        return
    if action == 'decline':
        text = ('Отказ зафиксирован. Он не препятствует оформлению заявки. Если вы ранее предоставляли согласие, для его отзыва используйте /legal.'
                if prompt['kind'] == 'consent' else
                'Отказ зафиксирован. Вы можете вернуться к документам через /legal. Ранее созданные заявки доступны через /menu.')
        await query.message.answer(text)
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
            await query.message.answer('Документы подтверждены. Повторно выберите услугу в каталоге или вернитесь к заказу в истории заявок.', reply_markup=kb.main_keyboard())
    elif prompt['continuation'] == 'edit':
        if await legal_flow.require(query.message, state, session_factory, query.from_user.id, continuation='edit'):
            await begin_registration(query.message, state, editing=True)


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
    await state.set_state(Registration.phone)
    await message.answer('Отправьте свой контакт или введите телефон вручную: 79901234567.', reply_markup=kb.phone_keyboard())


@router.message(Registration.full_name)
async def name_retry(message: Message):
    await message.answer('Пожалуйста, отправьте ФИО обычным текстом.')


async def finish(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession], phone: str, source: str):
    data = await state.get_data()
    if not data.get('full_name'):
        if await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='edit' if data.get('editing') else 'register'):
            await begin_registration(message, state, editing=bool(data.get('editing')))
        return
    async with session_factory.begin() as session:
        allowed = await consents.eligible(session, message.from_user.id, protect_write=True)
        if allowed:
            user = await save_profile(session, telegram_id=message.from_user.id,
                                  full_name=data['full_name'], phone=phone,
                                  phone_source=source, editing=bool(data.get('editing')))
            active = user is not None and user.is_active
    if not allowed:
        await state.clear()
        if await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='edit' if data.get('editing') else 'register'):
            await begin_registration(message, state, editing=bool(data.get('editing')))
        return
    await state.clear()
    if not active:
        await message.answer('Профиль недоступен. Обратитесь в диспетчерскую.', reply_markup=ReplyKeyboardRemove())
        return
    await message.answer('Профиль обновлён!' if data.get('editing') else '✅ Регистрация завершена!', reply_markup=kb.main_keyboard())


@router.message(Registration.phone, F.contact)
async def receive_contact(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    try:
        phone = validate_contact(message.contact.phone_number, message.contact.user_id, message.from_user.id)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await finish(message, state, session_factory, phone, 'telegram_contact')


@router.message(Registration.phone, F.text)
async def receive_phone(message: Message, state: FSMContext, session_factory: async_sessionmaker[AsyncSession]):
    try:
        phone = validate_phone(message.text)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await finish(message, state, session_factory, phone, 'manual')


@router.message(Registration.phone)
async def phone_retry(message: Message):
    await message.answer('Отправьте контакт или введите номер обычным текстом.')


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
        await message.answer(f'👤 Ваш профиль\n\nФИО: {user.full_name}\nТелефон: {user.phone}',
                             reply_markup=kb.keyboard([kb.EDIT], [kb.BACK]))
    elif message.text == kb.EDIT:
        if await legal_flow.require(message, state, session_factory, message.from_user.id, continuation='edit'):
            await begin_registration(message, state, editing=True)
    elif message.text == kb.CATALOG:
        await open_catalog(message, session_factory)
    elif message.text == kb.REQUESTS:
        await show_requests(message, session_factory)
    else:
        await message.answer('Вы можете оставить заявку через каталог. Диспетчер свяжется с вами по указанному в профиле номеру. Контактный номер диспетчерской пока не настроен.', reply_markup=kb.main_keyboard())


@router.message(StateFilter(None))
async def fallback(message: Message):
    await message.answer('Для начала или возврата в меню используйте /start.')


@router.error()
async def handle_error(event: ErrorEvent):
    # Avoid logging updates, exception messages or SQL parameters containing PII.
    logger.error('Client handler failed: %s', type(event.exception).__name__)
    message = event.update.message
    if message and message.chat.type == 'private':
        try:
            await message.answer('Временно не удалось выполнить действие. Повторите попытку или используйте /start.')
        except Exception:
            logger.warning('Could not send error response')
    return True
