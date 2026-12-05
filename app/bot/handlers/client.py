import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import ErrorEvent, Message, ReplyKeyboardRemove
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import keyboards as kb
from app.bot.states import Registration
from app.bot.handlers.catalog import open_catalog
from app.bot.handlers.requests import show_requests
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


@router.message(Registration.full_name, F.text)
async def receive_name(message: Message, state: FSMContext):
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
        await begin_registration(message, state, editing=bool(data.get('editing')))
        return
    async with session_factory.begin() as session:
        user = await save_profile(session, telegram_id=message.from_user.id,
                                  full_name=data['full_name'], phone=phone,
                                  phone_source=source, editing=bool(data.get('editing')))
        active = user is not None and user.is_active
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
        await begin_registration(message, state)
        return
    if not user.is_active:
        await message.answer('Доступ ограничен.', reply_markup=ReplyKeyboardRemove())
        return
    if message.text == kb.PROFILE:
        await message.answer(f'👤 Ваш профиль\n\nФИО: {user.full_name}\nТелефон: {user.phone}',
                             reply_markup=kb.keyboard([kb.EDIT], [kb.BACK]))
    elif message.text == kb.EDIT:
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
