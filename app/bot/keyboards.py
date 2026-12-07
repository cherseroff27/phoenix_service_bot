from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

CATALOG = '📋 Каталог услуг'
REQUESTS = '📦 Мои заявки'
PROFILE = '👤 Мой профиль'
CONTACT = '☎️ Связаться с нами'
LEGAL = '📄 Документы'
EDIT = '✏️ Изменить профиль'
CANCEL = 'Отмена'
BACK = '🏠 Главное меню'


def keyboard(*rows: list[str]) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=t) for t in row]
                                        for row in rows], resize_keyboard=True)


def main_keyboard() -> ReplyKeyboardMarkup:
    return keyboard([CATALOG], [REQUESTS, PROFILE], [CONTACT, LEGAL])


def phone_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text='📱 Поделиться своим контактом', request_contact=True)],
        [KeyboardButton(text=CANCEL)],
    ], resize_keyboard=True, one_time_keyboard=True)
