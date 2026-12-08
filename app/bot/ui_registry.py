"""Explicit registry of editable presentation slots; synthetic previews only.

No live screen changes, callback editing, templates or user data reads here.
Slot IDs (not preview strings or sample callback payloads) are persistence keys.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from types import MappingProxyType

from app.bot import account_screens as account, catalog_screens as cat, legal_screens as legal, wizard_screens as wizard
from app.bot.screens import CONTACT, Screen, Button, profile_screen


@dataclass(frozen=True, slots=True)
class Slot:
    id: str
    label: str
    default: str
    kind: str = 'text'

    @property
    def limit(self):
        return 64 if self.kind == 'button' else 120


@dataclass(frozen=True, slots=True)
class Entry:
    key: str
    title: str
    group: str
    sample: Screen
    fields: tuple[Slot, ...]
    protected: str


def text(key, label, default):
    return Slot(key, label, default)


def button(key, label, default):
    return Slot(key, label, default, 'button')


HOME_LINK = button('home', 'Возврат в главное меню', '🏠 Главное меню')
CATALOG_LINK = button('catalog', 'Переход в каталог', '📋 Каталог')
DIRECTIONS = button('directions', 'Возврат к направлениям', '‹ Направления')
CANCEL_ORDER = button('cancel', 'Отмена оформления', '✖ Отменить оформление')
CANCEL_PROFILE = button('cancel', 'Отмена ввода', '✖ Отмена')


def _entries():
    category = NS(id=1, name='Клининг')
    service = NS(id=1, name='Генеральная уборка', price=Decimal('3500'), price_unit=None, description='Уборка жилых помещений.')
    data = {'full_name': 'Иванов Иван Иванович', 'phone': '79900000000'}
    order = {'priority': 'urgent', 'urgent_call_fee': Decimal('1500'), 'service_name': service.name}
    r = NS(id=125, status_code='agreed', priority='urgent', service_name_snapshot=service.name,
        catalog_price_snapshot=service.price, catalog_price_unit_snapshot=None, agreed_price=Decimal('5000'),
        urgent_call_fee=Decimal('1500'), created_at=datetime(2026,12,7,10,tzinfo=timezone.utc),
        scheduled_at=datetime(2026,12,8,10,tzinfo=timezone.utc), comment='Пример описания задачи.')
    completed = NS(**{**vars(r), 'status_code': 'completed'})
    key = '0'*32
    yield Entry('contact','Связь с сервисом','Главное меню', CONTACT, (
        text('heading','Заголовок','☎ Связаться с нами'), button('catalog','Переход в каталог','📋 Каталог услуг'), HOME_LINK),
        'Контактные сведения и порядок связи с диспетчером.')
    yield Entry('catalog.root','Направления','Каталог',cat.category_list([category]),(
        text('heading','Заголовок','📋 Каталог услуг'),text('prompt','Подсказка','Выберите направление.'), HOME_LINK),
        'Названия направлений, номера страниц, количество направлений.')
    yield Entry('catalog.empty','Пустой каталог','Каталог',cat.category_list([]),(
        text('heading','Заголовок','📋 Каталог услуг'),text('empty','Подсказка','Пока нет доступных направлений. Загляните позже.'),HOME_LINK),
        'Доступность каталога определяется базой данных.')
    yield Entry('catalog.services','Список услуг','Каталог',cat.service_list(category,[service]),(
        text('heading','Заголовок','📋 Каталог услуг'),text('prompt','Подсказка','Выберите услугу, чтобы узнать подробности.'),DIRECTIONS,HOME_LINK),
        'Названия, цены, страницы, доступность услуг.')
    yield Entry('catalog.service','Карточка услуги','Каталог',cat.service_card(service,category),(
        text('price_heading','Заголовок цены','💳 Стоимость по каталогу'),text('description_heading','Заголовок описания','📝 Об услуге'),text('next_heading','Заголовок следующего шага','📞 Что дальше?'),
        button('order','Открытие мастера заказа','📝 Оставить заявку'),button('back','Возврат к услугам','‹ К услугам'),DIRECTIONS,HOME_LINK),
        'Название, описание и стоимость услуги, условия согласования стоимости и времени.')
    yield Entry('profile','Личный кабинет','Профиль',profile_screen(**data),(
        text('heading','Заголовок','👤 Мой профиль'),button('edit','Редактирование профиля','✏ Изменить профиль'),button('requests','Переход к заявкам','📦 Мои заявки'),button('legal','Переход к документам','📄 Документы'),HOME_LINK),
        'ФИО и телефон клиента.')
    for step,title,fields in (
        ('name','Ввод ФИО',(text('prompt','Подсказка','Введите фамилию, имя и отчество (при наличии).'),CANCEL_PROFILE)),
        ('phone','Ввод телефона',(button('name','Редактирование ФИО','‹ Изменить ФИО'),CANCEL_PROFILE)),
        ('confirm','Проверка профиля',(button('name','Редактирование ФИО','✏ Изменить ФИО'),button('phone','Редактирование телефона','✏ Изменить телефон'),CANCEL_PROFILE)),
    ):
        yield Entry('profile.'+step,title,'Регистрация',wizard.profile_screen(step,key,data),fields,
            'Нумерация шагов, персональные данные, форматы телефона, условия сохранения и подтверждение.')
    yield Entry('order.priority','Выбор приоритета','Оформление заявки',wizard.priority_screen(key,order['urgent_call_fee'],service.name,price='3 500 ₽'),(
        text('heading','Заголовок','📝 Новая заявка'),CANCEL_ORDER),
        'Виды приоритета, платная опция, её стоимость и условия, выбор клиента.')
    yield Entry('order.comment','Описание задачи','Оформление заявки',wizard.comment_screen(key,order),(
        text('heading','Заголовок','📝 Оформление заявки'),button('priority','Возврат к выбору приоритета','‹ Изменить приоритет'),CANCEL_ORDER),
        'Приоритет, доплата и инструкция по описанию задачи.')
    yield Entry('order.confirm','Проверка заявки','Оформление заявки',wizard.confirmation_screen(key,service,order,r.comment),(
        text('heading','Заголовок','📝 Оформление заявки'),button('comment','Редактирование комментария','✏ Изменить комментарий'),button('priority','Возврат к приоритету','‹ Изменить приоритет'),CANCEL_ORDER),
        'Услуга, приоритет, цена, доплата, комментарий и кнопка подтверждения заказа.')
    yield Entry('order.materials','Фото и видео','Оформление заявки',wizard.materials_screen(key,[{'kind':'photo'}]),(
        text('heading','Заголовок','📎 Сопроводительные материалы'),
        button('remove','Удаление последнего файла','Удалить последний файл'),
        button('clear','Очистка вложений','Очистить вложения')),
        'Количество и лимиты файлов, правила передачи, кнопки подтверждения и отмены. Кнопки удаления доступны только при наличии вложений.')
    yield Entry('order.success','Заявка оформлена','Оформление заявки',wizard.success_screen('ФН-000125','Новая'),(
        text('hint','Подсказка','Отслеживайте статус в разделе «Мои заявки».'),HOME_LINK),
        'Номер заявки, статус и сообщение о связи с диспетчером.')
    for history in (False, True):
        yield Entry('requests.history' if history else 'requests.active','История заявок' if history else 'Активные заявки','Заявки',account.history_screen([(completed,'Завершена') if history else (r,'Согласована')],0,1,history=history),(
            text('heading','Заголовок','📁 История заявок' if history else '📦 Активные заявки'),
            button('switch','Переключение списка','📦 Активные' if history else '📁 История'),CATALOG_LINK,HOME_LINK),
            'Номера заявок, услуги, статусы, даты, цены, доплаты и страницы.')
    yield Entry('requests.detail','Карточка заявки','Заявки',account.detail_screen(completed,'Завершена',0,True,terminal=True),(
        text('time_heading','Заголовок времени','📅 Дата и время'),text('price_heading','Заголовок стоимости','💳 Стоимость'),text('comment_heading','Заголовок комментария','📝 Ваш комментарий'),button('refresh','Обновление карточки','↻ Обновить'),button('repeat','Повторный заказ','🔁 Повторить заказ'),HOME_LINK),
        'Номер, статус, согласованное время, цены, доплата и комментарий клиента.')
    yield Entry('legal.menu','Список документов','Документы',legal.menu_screen(has_consent=True,registered=True,versions={'terms':1,'privacy':2,'consent':1}),(
        text('heading','Заголовок','📄 Правовая информация'),HOME_LINK),
        'Названия и полные тексты документов, редакции, юридические пояснения, подтверждения и отзыв согласия.')
    yield Entry('legal.status','Мои подтверждения','Документы',legal.status_screen('Мои подтверждения\n\nПользовательское соглашение: принято.',registered=True),(
        button('back','Возврат к документам','‹ Все документы'),HOME_LINK),
        'Фактическое состояние подтверждений и редакции документов.')


REGISTRY = MappingProxyType({entry.key: entry for entry in _entries()})


def defaults(entry):
    return {field.id: field.default for field in entry.fields}


def preview(entry, values):
    """Apply explicitly enumerated slots to synthetic sample, never client messages."""
    text_map = {f.default: values[f.id] for f in entry.fields if f.kind == 'text'}
    buttons = {f.default: values[f.id] for f in entry.fields if f.kind == 'button'}
    return Screen(entry.key, '\n'.join(text_map.get(line,line) for line in entry.sample.text.split('\n')),
        tuple(tuple(Button(buttons.get(b.text,b.text),b.action) for b in row) for row in entry.sample.rows))
