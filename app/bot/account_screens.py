"""Read-only client screens. Only explicitly public request fields are used."""
from app.bot.screens import Button, Screen, Navigation, HOME_BUTTON, RequestAction, RequestTarget as T
from app.bot.catalog_screens import clip, one_line, units
from app.services import requests, catalog, urgent_call

STATUS_ICONS = {'new': '🆕', 'in_progress': '📞', 'agreed': '📅', 'performing': '🛠', 'completed': '✅', 'rejected': '✖'}


def link(label, target, item_id=None, page=0, history=False):
    return Button(clip(label, 64), RequestAction(target, item_id, page, history))


def back(page, history):
    return link('‹ К истории' if history else '‹ К активным заявкам', T.LIST, page=page, history=history)


def status_label(r, name):
    return STATUS_ICONS.get(r.status_code, '•') + ' ' + clip(one_line(name), 200)


def history_screen(items, page, pages, *, history=False):
    lines = ['📁 История заявок' if history else '📦 Активные заявки', '']
    rows = []
    for r, name in items:
        number = requests.request_number(r.id)
        service = clip(one_line(r.service_name_snapshot), 160)
        lines.extend([f'{number} · {service}', status_label(r, name) + ' · ' + requests.local_date(r.created_at)])
        if r.urgent_call_fee is not None:
            lines.append('⚡ Внеочередной вызов: +' + catalog.format_price(r.urgent_call_fee))
        lines.append('')
        rows.append((link(f'{number} · {service}', T.DETAIL, r.id, page, history),))
    if not items:
        lines.append('В истории пока нет заявок.' if history else 'У вас нет активных заявок. Выберите услугу в каталоге.')
    else:
        lines.append(f'Страница {page + 1} из {pages}')
    nav = []
    if page > 0:
        nav.append(link('‹ Предыдущая', T.LIST, page=page-1, history=history))
    if page + 1 < pages:
        nav.append(link('Следующая ›', T.LIST, page=page+1, history=history))
    if nav:
        rows.append(tuple(nav))
    rows.append((link('📦 Активные' if history else '📁 История', T.LIST, history=not history),))
    rows.append((Button('📋 Каталог', Navigation.CATALOG), HOME_BUTTON))
    return Screen('requests.history' if history else 'requests.active', '\n'.join(lines), tuple(rows))


def unavailable(page, history):
    return Screen('requests.unavailable', 'Заявка не найдена или недоступна.', ((back(page, history), HOME_BUTTON),))


def detail_screen(r, name, page, history, *, terminal):
    lines = [f'📋 Заявка № {requests.request_number(r.id)}', '', r.service_name_snapshot,
             status_label(r, name), '', '📅 Дата и время', 'Создана: ' + requests.local_date(r.created_at),
             ('Согласованное время: ' + requests.local_date(r.scheduled_at) + ' (UTC+3)' if r.scheduled_at is not None else 'Время оказания услуги: уточняется.'),
             '', '💳 Стоимость', 'По каталогу при оформлении: ' + catalog.format_price(r.catalog_price_snapshot, r.catalog_price_unit_snapshot)]
    if r.urgent_call_fee is not None:
        lines.append(urgent_call.fee_text(r.urgent_call_fee))
    else:
        lines.append('Платный внеочередной вызов: не выбран.')
    lines.append('Согласованная итоговая стоимость: ' + catalog.format_price(r.agreed_price) if r.agreed_price is not None else 'Итоговую стоимость согласует диспетчер.')
    lines += ['', 'Приоритет: ' + requests.PRIORITY_NAMES.get(r.priority, r.priority)]
    if getattr(r, 'materials', None):
        lines.append(f'📎 Сопроводительные материалы: {len(r.materials)}')
    lines += ['', '📝 Ваш комментарий']
    # The static headings occupy known positions, not matches in the comment.
    spans = tuple((slot, sum(len(line)+1 for line in lines[:index]),
                   sum(len(line)+1 for line in lines[:index])+len(lines[index]))
                  for slot, index in (('time_heading',5), ('price_heading',9), ('comment_heading',len(lines)-1)))
    head = '\n'.join(lines) + '\n'
    rows = []
    if units(head + r.comment) > 4096:
        text = head + 'Откройте полный комментарий отдельной кнопкой.'
        rows.append((link('📝 Полный комментарий', T.COMMENT, r.id, page, history),))
    else:
        text = head + r.comment
    if terminal:
        rows.append((link('🔁 Повторить заказ', T.REPEAT, r.id),))
    rows.append((link('↻ Обновить', T.DETAIL, r.id, page, history),))
    rows.append((back(page, history), HOME_BUTTON))
    return Screen('requests.detail', text, tuple(rows), text_slots=spans)


def comment_screen(r, page, history):
    # DB enforces <=2000 Unicode characters, at most 4000 UTF-16 units.
    text = '📝 Комментарий к заявке ' + requests.request_number(r.id) + '\n\n' + r.comment
    return Screen('requests.comment', text, ((link('‹ К заявке', T.DETAIL, r.id, page, history), HOME_BUTTON),))
