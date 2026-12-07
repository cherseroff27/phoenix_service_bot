"""Pure catalogue screen builders. The database and Telegram transport stay outside."""
from app.bot.screens import Button, CatalogAction, CatalogTarget, HOME_BUTTON, Screen
from app.services.catalog import format_price, paginate


def units(text: str) -> int:
    return len(text.encode('utf-16-le')) // 2


def clip(text: str, limit: int) -> str:
    if units(text) <= limit:
        return text
    if limit <= 0:
        return ''
    return text.encode('utf-16-le')[:(limit - 1) * 2].decode('utf-16-le', errors='ignore').rstrip() + '…'


def one_line(text: str) -> str:
    return ' '.join(text.split())


def action(target, item_id=None, page=0):
    return CatalogAction(target, item_id, page)


def root_button(page=0):
    return Button('‹ Направления', action(CatalogTarget.ROOT, page=page))


def nav_row(target, item_id, page, pages):
    row = []
    if page > 0:
        row.append(Button('‹ Предыдущая', action(target, item_id, page - 1)))
    if page + 1 < pages:
        row.append(Button('Следующая ›', action(target, item_id, page + 1)))
    return tuple(row)


def category_list(categories, page=0):
    items, page, pages = paginate(categories, page)
    if not items:
        return Screen('catalog.empty', '📋 Каталог услуг\n\nПока нет доступных направлений. Загляните позже.', ((HOME_BUTTON,),))
    rows = [(Button(clip(f'{i}. {one_line(c.name)}', 64), action(CatalogTarget.CATEGORY, c.id)),) for i, c in enumerate(items, 1)]
    nav = nav_row(CatalogTarget.ROOT, None, page, pages)
    if nav:
        rows.append(nav)
    rows.append((HOME_BUTTON,))
    names = '\n'.join(f'{i}. {one_line(c.name)}' for i, c in enumerate(items, 1))
    text = f'📋 Каталог услуг\n\nВыберите направление.\n\n{names}\n\nСтраница {page + 1} из {pages} · Направлений: {len(categories)}'
    return Screen('catalog.root', text, tuple(rows))


def unavailable(kind):
    text = 'Это направление больше недоступно.' if kind == 'category' else 'Эта услуга больше недоступна.'
    return Screen('catalog.unavailable', f'📋 Каталог услуг\n\n{text}\nВыберите другое направление.', ((root_button(), HOME_BUTTON),))


def service_list(category, services, page=0, root_page=0):
    items, page, pages = paginate(services, page)
    heading = f'📋 Каталог услуг\n\n{one_line(category.name)}'
    rows = []
    lines = []
    for i, service in enumerate(items, 1):
        name = clip(one_line(service.name), 200)
        price = one_line(format_price(service.price, service.price_unit))
        lines.append(f'{i}. {name}\n    {price}')
        rows.append((Button(clip(f'{i}. {name}', 64), action(CatalogTarget.SERVICE, service.id, page)),))
    nav = nav_row(CatalogTarget.CATEGORY, category.id, page, pages)
    if nav:
        rows.append(nav)
    rows.append((root_button(root_page), HOME_BUTTON))
    text = (heading + '\n\n' + '\n\n'.join(lines) + f'\n\nСтраница {page + 1} из {pages} · Услуг: {len(services)}\nВыберите услугу, чтобы узнать подробности.') if items else heading + '\n\nПока нет доступных услуг в этом направлении.'
    return Screen('catalog.services', text, tuple(rows))


def service_card(service, category, page=0, root_page=0):
    prefix = f'📋 {one_line(category.name)}\n\n{one_line(service.name)}\n\n'
    price_heading = '💳 Стоимость по каталогу'
    description_heading = '📝 Об услуге'
    next_heading = '📞 Что дальше?'
    middle = '\n' + one_line(format_price(service.price, service.price_unit)) + '\n\n'
    head = prefix + price_heading + middle + description_heading + '\n'
    tail = '\n\n' + next_heading + '\nОставьте заявку. Диспетчер уточнит задачу, итоговую стоимость и время выполнения работ.'
    desc = (service.description or '').strip() or 'Подробности уточнит диспетчер.'
    # Preserve price, controls and the important caveat even for very long descriptions.
    text = head + clip(desc, min(3000, 4096 - units(head) - units(tail))) + tail
    spans = (('price_heading', len(prefix), len(prefix)+len(price_heading)),
             ('description_heading', len(head)-len(description_heading)-1, len(head)-1),
             ('next_heading', len(text)-len(tail)+2, len(text)-len(tail)+2+len(next_heading)))
    return Screen('catalog.service', text, (
        (Button('📝 Оставить заявку', action(CatalogTarget.ORDER, service.id)),),
        (Button('‹ К услугам', action(CatalogTarget.CATEGORY, category.id, page)),),
        (root_button(root_page), HOME_BUTTON),
    ), text_slots=spans)
