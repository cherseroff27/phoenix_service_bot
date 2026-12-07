"""Legal document drafts and immutable publication snapshots; callers own transactions."""
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import func, select

from app.database.models import Employee, LegalCompany, LegalDraft, LegalVersion

KINDS = {'terms': 'Пользовательское соглашение', 'privacy': 'Политика обработки персональных данных',
         'consent': 'Согласие на обработку персональных данных'}
FIELDS = {'company_name': 'Полное наименование компании', 'inn': 'ИНН', 'ogrn': 'ОГРН',
          'address': 'Юридический адрес', 'phone': 'Телефон', 'email': 'Электронная почта',
          'service_name': 'Название сервиса', 'bot_username': 'Имя Telegram-бота',
          'website': 'Сайт', 'database_country': 'Страна размещения базы данных'}
DEFAULT_COMPANY = {'company_name': 'ООО «Феникс-Трэйд»', 'inn': '9001015172', 'ogrn': '1239000000843',
    'address': '272319, Запорожская область, г. Мелитополь, ул. 8 Марта, д. 8',
    'phone': '+7 (990) 297-50-35', 'email': 'fenix.client2026@gmail.com',
    'service_name': 'Феникс Сервис', 'bot_username': '@fenix_service_24_bot',
    'website': 'https://biznes-zakupki.ru/', 'database_country': 'Россия'}
DETAILS = ('\n\nРеквизиты\n{{company_name}}\nИНН {{inn}}, ОГРН {{ogrn}}\n'
           'Адрес: {{address}}\nТелефон: {{phone}}\nЭлектронная почта: {{email}}\n'
           'Telegram: {{bot_username}}\nСайт: {{website}}')
DEFAULT_TEMPLATES = {
    'terms': '''Пользовательское соглашение сервиса «{{service_name}}»

1. Общие положения
Сервис {{bot_username}} принадлежит {{company_name}} и предназначен для приёма заявок на бытовые услуги и связи с диспетчером. Соглашение регулирует использование сервиса, но не заменяет договор на выполнение работ.

2. Регистрация и заявки
Для оформления заявки пользователь предоставляет необходимые достоверные контактные сведения. Диспетчер уточняет объём работ, адрес, сроки и стоимость. Заявка является предварительным обращением, если иное не следует из закона или действий сторон.

3. Исполнение заказа
Компания организует выполнение работ с привлечением сотрудников и самостоятельных исполнителей. Сторона договора и ответственность определяются условиями конкретного заказа. До заключения договора клиенту сообщаются сведения об исполнителе и условия работ. Договор оформляет диспетчер, по окончании работ оформляется акт.
[УТОЧНИТЬ: от чьего имени заключается договор, порядок расчётов и выдачи чека.]

4. Стоимость и отмена
Предварительная цена уточняется при согласовании. Дополнительные платные работы согласовываются с клиентом. Отмена и расчёты производятся согласно договору и применимому законодательству.

5. Права сторон
Пользователь вправе получать достоверную информацию и обращаться с претензиями. Соглашение не ограничивает законные права потребителя. Временная недоступность Telegram не прекращает ранее возникших обязательств.

6. Персональные данные
Порядок обработки определяется отдельной политикой. Когда требуется согласие, оно предоставляется отдельным действием.

7. Изменение соглашения
Новые редакции публикуются отдельно. Они не изменяют автоматически ранее согласованные условия заказа.'''+DETAILS,
    'privacy': '''Политика обработки персональных данных сервиса «{{service_name}}»

1. Оператор и область применения
Оператор — {{company_name}}. Политика относится к обработке данных через {{bot_username}}, диспетчерскую и информационные системы оператора.

2. Категории данных и цели
Регистрация и профиль: Telegram ID, ФИО, телефон — для идентификации и связи.
Обработка заказов: контактные данные, адрес выполнения работ, описание заявки, условия и история заказа — для согласования и исполнения договора.
Поддержка: сведения об обращении и заказе — для ответа клиенту и рассмотрения претензий.
Подтверждения: идентификатор пользователя, версия документа, время и способ подтверждения — для фиксации юридически значимых действий.
[УТОЧНИТЬ: точный состав данных, правовые основания и сроки хранения по каждой цели.]

3. Способы обработки
В пределах установленных целей осуществляются сбор, запись, систематизация, хранение, уточнение, использование, предоставление, блокирование, удаление и уничтожение данных с использованием средств автоматизации и без них.

4. Получатели
Доступ предоставляется уполномоченным сотрудникам. Самостоятельным исполнителям передаются только необходимые сведения при наличии законного основания.
[УТОЧНИТЬ: перечень получателей и лиц, обрабатывающих данные по поручению оператора.]

5. Инфраструктура
Место размещения базы данных: {{database_country}}. Telegram является отдельной платформой (https://telegram.org/privacy).
[УТОЧНИТЬ: условия трансграничной передачи, размещение резервных копий и фактические меры защиты.]

6. Хранение и права пользователей
Данные хранятся в пределах установленных целей и сроков. Пользователь вправе обратиться за уточнением, доступом, прекращением обработки или отзывом согласия в предусмотренных законом случаях. Обращения направляются по контактам оператора.
[УТОЧНИТЬ: порядок уничтожения, сроки хранения и ответственного за обработку данных.]'''+DETAILS,
    'consent': '''Согласие на обработку персональных данных
Сервис «{{service_name}}»

1. Оператор
{{company_name}}, ИНН {{inn}}, ОГРН {{ogrn}}, адрес: {{address}}.

2. Цель
Сохранение профиля для повторного использования сервиса без повторного ввода контактных данных.
[УТОЧНИТЬ: необходимость согласия и добровольность этой функции.]

3. Данные и действия
ФИО, телефон и идентификатор Telegram. В пределах указанной цели — сбор, запись, систематизация, хранение, уточнение, использование, блокирование, удаление и уничтожение с использованием средств автоматизации и без них.
[УТОЧНИТЬ: срок действия и лица, обрабатывающие данные по поручению оператора.]

4. Отзыв
Согласие может быть отозвано обращением на {{email}} или по юридическому адресу. Дальнейшая обработка допускается при наличии иного предусмотренного законом основания.

5. Подтверждение
Согласие предоставляется отдельным действием пользователя после ознакомления с полным текстом. Согласие не распространяется на рекламные сообщения.'''+DETAILS,
}
MAX_TEMPLATE = 30000
LEGAL_LOCK = 0x50484F454C4547
ACTIVATION_KEY = '_enforcement'
TOKEN = re.compile(r'\{\{([a-z_]+)\}\}')


class LegalError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def check_kind(kind):
    if kind not in KINDS:
        raise LegalError('Документ не найден.', 404)
    return kind


def clean_company(values):
    if set(values) != set(FIELDS):
        raise LegalError('Заполните все реквизиты.')
    result = {}
    for key, value in values.items():
        if not isinstance(value, str):
            raise LegalError('Некорректные реквизиты.')
        value = value.strip()
        if not value or len(value) > 500 or any(ord(c)<32 for c in value) or '{' in value or '}' in value:
            raise LegalError(f'Некорректное поле «{FIELDS[key]}».')
        result[key] = value
    for key, pattern in {'inn': r'(?:[0-9]{10}|[0-9]{12})', 'ogrn': r'(?:[0-9]{13}|[0-9]{15})',
                         'bot_username': r'@[A-Za-z0-9_]{5,32}', 'email': r'[^\s@]+@[^\s@]+\.[^\s@]+'}.items():
        if not re.fullmatch(pattern, result[key]):
            raise LegalError(f'Некорректное поле «{FIELDS[key]}».')
    try:
        site = urlsplit(result['website'])
        if site.scheme != 'https' or not site.hostname or site.username or site.password or any(c.isspace() for c in result['website']):
            raise ValueError
    except ValueError:
        raise LegalError('Укажите корректный HTTPS-адрес сайта.') from None
    return result


def render_template(template, company):
    if not isinstance(template, str) or not 1 <= len(template.strip()) <= MAX_TEMPLATE or len(template) > MAX_TEMPLATE:
        raise LegalError('Введите текст документа (до 30 000 символов).')
    if any(ord(c)<32 and c not in '\n\r\t' for c in template):
        raise LegalError('Текст содержит недопустимые символы.')
    def replace(match):
        key = match.group(1)
        if key not in FIELDS:
            raise LegalError(f'Неизвестная переменная: {key}.')
        return company[key]
    if '{' in TOKEN.sub('', template) or '}' in TOKEN.sub('', template):
        raise LegalError('Некорректная переменная. Используйте только {{название_поля}} из списка.')
    body = TOKEN.sub(replace, template).replace('\r\n', '\n').replace('\r', '\n').strip()
    if len(body) > MAX_TEMPLATE:
        raise LegalError('Готовый документ превышает 30 000 символов.')
    return body


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def snapshot_token(company, template, company_revision, draft_revision):
    return digest(json.dumps([company,template,company_revision,draft_revision], ensure_ascii=False, sort_keys=True))


async def lock_admin(session, actor_id):
    actor = await session.scalar(select(Employee).where(Employee.id==actor_id).with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise LegalError('Доступ разрешён только администратору.', 403)
    await session.execute(select(func.pg_advisory_xact_lock(LEGAL_LOCK)))


async def company_data(session):
    row = await session.get(LegalCompany, 1, populate_existing=True)
    return ({key: row.fields[key] for key in FIELDS}, row.revision) if row else (dict(DEFAULT_COMPANY), 0)


def activation_record(row):
    """Reserved metadata is not a template variable or part of company snapshots."""
    if row is None or ACTIVATION_KEY not in row.fields:
        return None
    value = row.fields[ACTIVATION_KEY]
    if (not isinstance(value, dict) or value.get('active') is not True
            or not isinstance(value.get('activated_at'), str)
            or type(value.get('activated_by_id')) is not int
            or not isinstance(value.get('versions'), dict)
            or set(value['versions']) != {'terms', 'privacy'}):
        # A malformed persisted marker must not silently disable enforcement.
        raise LegalError('Некорректное состояние обязательных подтверждений.', 409)
    return value


async def enforcement_active(session):
    row = await session.get(LegalCompany, 1, populate_existing=True)
    return activation_record(row) is not None


async def activation_preview(session):
    row = await session.get(LegalCompany, 1, populate_existing=True)
    record = activation_record(row)
    versions = {kind: await current_version(session, kind) for kind in ('terms', 'privacy')}
    snapshot = {kind: {'id': version.id, 'number': version.number, 'sha256': version.content_hash}
                for kind, version in versions.items() if version is not None}
    return dict(record=record, versions=snapshot, ready=len(snapshot)==2,
                token=digest(json.dumps(snapshot, sort_keys=True)))


async def activate_enforcement(session, actor_id, expected_token, confirmed):
    if confirmed != 'yes':
        raise LegalError('Подтвердите утверждение документов и включение обязательных подтверждений.')
    await lock_admin(session, actor_id)
    preview = await activation_preview(session)
    if preview['record'] is not None:
        raise LegalError('Обязательные подтверждения уже включены.', 409)
    if not preview['ready']:
        raise LegalError('Сначала опубликуйте пользовательское соглашение и политику.')
    if expected_token != preview['token']:
        raise LegalError('Редакции документов изменились. Обновите страницу и проверьте их.', 409)
    record = dict(active=True, activated_at=datetime.now(timezone.utc).isoformat(),
                  activated_by_id=actor_id, versions=preview['versions'])
    row = await session.get(LegalCompany, 1, populate_existing=True)
    if row is None:
        session.add(LegalCompany(id=1, fields={**DEFAULT_COMPANY, ACTIVATION_KEY: record},
                                 revision=1, updated_by_id=actor_id))
    else:
        row.fields = {**row.fields, ACTIVATION_KEY: record}
        row.revision += 1
        row.updated_by_id = actor_id
    await session.flush()


async def save_company(session, actor_id, values, expected_revision):
    values = clean_company(values)
    await lock_admin(session, actor_id)
    row = await session.get(LegalCompany, 1, populate_existing=True)
    if expected_revision != (row.revision if row else 0):
        raise LegalError('Реквизиты уже изменены. Обновите страницу.', 409)
    if row is None:
        session.add(LegalCompany(id=1, fields=values, revision=1, updated_by_id=actor_id))
    else:
        record = activation_record(row)
        if record is not None:
            values[ACTIVATION_KEY] = record
        row.fields, row.revision, row.updated_by_id = values, row.revision+1, actor_id
    await session.flush()


async def draft_data(session, kind):
    check_kind(kind)
    company, cr = await company_data(session)
    row = await session.get(LegalDraft, kind, populate_existing=True)
    template, dr = (row.template, row.revision) if row else (DEFAULT_TEMPLATES[kind], 0)
    return dict(kind=kind, template=template, company=company, body=render_template(template, company),
                token=snapshot_token(company, template, cr, dr), draft_revision=dr)


async def save_draft(session, actor_id, kind, template, expected_token):
    await lock_admin(session, actor_id)
    draft = await draft_data(session, kind)
    if draft['token'] != expected_token:
        raise LegalError('Черновик или реквизиты изменены. Обновите страницу.', 409)
    render_template(template, draft['company'])
    row = await session.get(LegalDraft, kind)
    if row is None:
        session.add(LegalDraft(kind=kind, template=template, revision=1, updated_by_id=actor_id))
    else:
        row.template, row.revision, row.updated_by_id = template, row.revision+1, actor_id
    await session.flush()


async def current_version(session, kind):
    check_kind(kind)
    return await session.scalar(select(LegalVersion).where(LegalVersion.kind==kind).order_by(LegalVersion.number.desc()).limit(1))


async def history(session, kind, limit=30):
    check_kind(kind)
    return list((await session.scalars(select(LegalVersion).where(LegalVersion.kind==kind).order_by(LegalVersion.number.desc()).limit(limit))).all())


async def version_by_number(session, kind, number):
    check_kind(kind)
    if not 1 <= number <= 2**31-1:
        return None
    return await session.scalar(select(LegalVersion).where(LegalVersion.kind==kind, LegalVersion.number==number))


async def publish(session, actor_id, kind, expected_token, confirmed):
    if confirmed != 'yes':
        raise LegalError('Подтвердите проверку текста и разрешение на публикацию.')
    await lock_admin(session, actor_id)
    draft = await draft_data(session, kind)
    if draft['token'] != expected_token:
        raise LegalError('Предпросмотр устарел. Откройте его повторно.', 409)
    if draft['draft_revision'] == 0:
        raise LegalError('Сначала сохраните отредактированный черновик.')
    body = draft['body']
    if re.search(r'\[\s*(?:УТОЧНИТЬ|УКАЗАТЬ|УТВЕРДИТЬ)', body, re.I):
        raise LegalError('В тексте остались пометки для согласования. Устраните их до публикации.')
    previous = await current_version(session, kind)
    checksum = digest(body)
    if previous is not None and previous.content_hash == checksum:
        raise LegalError('Этот текст уже опубликован.', 409)
    version = LegalVersion(kind=kind, number=(previous.number+1 if previous else 1),
                           body=body, content_hash=checksum, company_snapshot=draft['company'],
                           template_snapshot=draft['template'], published_by_id=actor_id,
                           published_at=datetime.now(timezone.utc))
    session.add(version)
    await session.flush()
    return version


def telegram_chunks(body, limit=3500):
    """Plain-text chunks, bounded by UTF-16 units, including non-BMP characters."""
    chunks, part, units = [], [], 0
    for char in body:
        size = 2 if ord(char)>0xffff else 1
        if units+size>limit:
            chunks.append(''.join(part)); part=[]; units=0
        part.append(char); units += size
    if part:
        chunks.append(''.join(part))
    return chunks
