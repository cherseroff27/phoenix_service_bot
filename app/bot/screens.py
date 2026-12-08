"""Typed, transport-independent screen definitions. No business actions or DB access."""
from dataclasses import dataclass, field
from enum import StrEnum


class Navigation(StrEnum):
    HOME = 'nav:home'
    CATALOG = 'nav:catalog'
    REQUESTS = 'nav:requests'
    PROFILE = 'nav:profile'
    CONTACT = 'nav:contact'
    LEGAL = 'nav:legal'
    EDIT_PROFILE = 'nav:edit'


class CatalogTarget(StrEnum):
    ROOT = 'r'
    CATEGORY = 'c'
    SERVICE = 's'
    ORDER = 'order'


@dataclass(frozen=True, slots=True)
class CatalogAction:
    """Typed dynamic catalogue action; wire format stays compatible with v1.3."""
    target: CatalogTarget
    item_id: int | None = None
    page: int = 0

    def __post_init__(self):
        if not isinstance(self.target, CatalogTarget):
            raise ValueError('Unknown catalogue target')
        if type(self.page) is not int or not 0 <= self.page <= 999_999_999:
            raise ValueError('Invalid page')
        if self.target == CatalogTarget.ROOT:
            if self.item_id is not None:
                raise ValueError('Root does not have an item')
        elif type(self.item_id) is not int or not 0 < self.item_id <= 2**63 - 1:
            raise ValueError('Invalid item id')
        if self.target == CatalogTarget.ORDER and self.page != 0:
            raise ValueError('Order does not have a page')

    @property
    def value(self) -> str:
        if self.target == CatalogTarget.ROOT:
            return f'cat:r:{self.page}'
        if self.target == CatalogTarget.ORDER:
            return f'req:new:{self.item_id}'
        return f'cat:{self.target.value}:{self.item_id}:{self.page}'


class WizardTarget(StrEnum):
    ORDER_NORMAL = 'normal'
    ORDER_URGENT = 'urgent'
    ORDER_PAID = 'paid'
    ORDER_CONFIRM = 'ok'
    ORDER_COMMENT = 'edit'
    ORDER_PRIORITY = 'priority'
    ORDER_CANCEL = 'cancel'
    ORDER_BACK = 'back'
    ORDER_MATERIALS = 'materials'
    ORDER_MATERIALS_DONE = 'materials_done'
    ORDER_MATERIALS_REMOVE = 'materials_remove'
    ORDER_MATERIALS_CLEAR = 'materials_clear'
    PROFILE_NAME = 'name'
    PROFILE_PHONE = 'phone'
    PROFILE_CONFIRM = 'save'
    PROFILE_CANCEL = 'stop'


@dataclass(frozen=True, slots=True)
class WizardAction:
    target: WizardTarget
    nonce: str

    def __post_init__(self):
        if not isinstance(self.target, WizardTarget) or len(self.nonce) != 32 or any(c not in '0123456789abcdef' for c in self.nonce):
            raise ValueError('Invalid wizard action')

    @property
    def value(self):
        if self.target in (WizardTarget.ORDER_NORMAL, WizardTarget.ORDER_URGENT, WizardTarget.ORDER_PAID):
            return f'req:p:{self.nonce}:{self.target.value}'
        prefix = 'reg' if self.target in (WizardTarget.PROFILE_NAME, WizardTarget.PROFILE_PHONE, WizardTarget.PROFILE_CONFIRM, WizardTarget.PROFILE_CANCEL) else 'req'
        return f'{prefix}:{self.target.value}:{self.nonce}'


class RequestTarget(StrEnum):
    LIST = 'l'
    DETAIL = 'd'
    COMMENT = 'c'
    REPEAT = 'repeat'


@dataclass(frozen=True, slots=True)
class RequestAction:
    target: RequestTarget
    item_id: int | None = None
    page: int = 0
    history: bool = False

    def __post_init__(self):
        if not isinstance(self.target, RequestTarget) or type(self.page) is not int or not 0 <= self.page <= 999_999_999 or type(self.history) is not bool:
            raise ValueError('Invalid request action')
        if self.target == RequestTarget.LIST:
            if self.item_id is not None:
                raise ValueError('List does not have a request id')
        elif type(self.item_id) is not int or not 0 < self.item_id <= 2**63 - 1:
            raise ValueError('Invalid request id')
        if self.target == RequestTarget.REPEAT and (self.page or self.history):
            raise ValueError('Repeat does not have a page')

    @property
    def value(self):
        section = 'h' if self.history else 'a'
        if self.target == RequestTarget.LIST:
            return f'req:l:{self.page}:{section}'
        if self.target == RequestTarget.REPEAT:
            return f'req:repeat:{self.item_id}'
        return f'req:{self.target.value}:{self.item_id}:{self.page}:{section}'


class LegalAction(StrEnum):
    MENU = 'legal:menu'
    TERMS = 'legal:view:terms'
    PRIVACY = 'legal:view:privacy'
    CONSENT = 'legal:view:consent'
    STATUS = 'legal:status'
    WITHDRAW = 'legal:withdraw'


@dataclass(frozen=True, slots=True)
class Button:
    text: str
    action: Navigation | CatalogAction | WizardAction | RequestAction | LegalAction

    def __post_init__(self):
        if not self.text.strip() or len(self.text.encode('utf-16-le')) // 2 > 64:
            raise ValueError('Invalid button label')
        if not isinstance(self.action, (Navigation, CatalogAction, WizardAction, RequestAction, LegalAction)):
            raise ValueError('Unknown navigation action')


@dataclass(frozen=True, slots=True)
class Screen:
    key: str
    text: str
    rows: tuple[tuple[Button, ...], ...]
    # Explicit static text spans; never mark user data or comments.
    text_slots: tuple[tuple[str, int, int], ...] = field(default=(), compare=False, repr=False)
    # Optional normalized service image; not persisted in the constructor snapshot.
    illustration: bytes | None = field(default=None, compare=False, repr=False)

    def __post_init__(self):
        if not self.text.strip() or len(self.text.encode('utf-16-le')) // 2 > 4096:
            raise ValueError('Invalid screen text')
        if not self.rows or len(self.rows) > 8 or any(not 1 <= len(row) <= 3 for row in self.rows):
            raise ValueError('Invalid button layout')
        actions = [b.action.value for row in self.rows for b in row]
        if len(actions) != len(set(actions)):
            raise ValueError('Duplicate action')


HOME_BUTTON = Button('🏠 Главное меню', Navigation.HOME)
HOME = Screen('home', '🔥 Феникс Сервис\n\nПомощь по дому и для бизнеса в Мелитополе.\n\nКак оформить заказ?\n1. Выберите услугу в каталоге.\n2. Опишите задачу.\n3. Диспетчер свяжется с вами и согласует стоимость и время.\n\nВыберите нужный раздел:', (
    (Button('📋 Каталог услуг', Navigation.CATALOG),),
    (Button('📦 Мои заявки', Navigation.REQUESTS), Button('👤 Профиль', Navigation.PROFILE)),
    (Button('☎ Связаться с нами', Navigation.CONTACT),),
    (Button('📄 Документы', Navigation.LEGAL),),
))
CONTACT_UNSET = 'Контактный номер диспетчерской пока не настроен.'
CONTACT = Screen('contact', '☎ Связаться с нами\n\nОставьте заявку через каталог. Диспетчер свяжется с вами по номеру из профиля.\n\n' + CONTACT_UNSET, (
    (Button('📋 Каталог услуг', Navigation.CATALOG),), (HOME_BUTTON,),
))


def profile_screen(full_name: str, phone: str) -> Screen:
    return Screen('profile', f'👤 Мой профиль\n\nФИО: {full_name}\nТелефон: {phone}\n\nВы можете обновить свои контактные данные.', (
        (Button('✏ Изменить профиль', Navigation.EDIT_PROFILE),),
        (Button('📦 Мои заявки', Navigation.REQUESTS), Button('📄 Документы', Navigation.LEGAL)),
        (HOME_BUTTON,),
    ))
