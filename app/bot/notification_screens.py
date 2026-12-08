"""Plain-text notification presentation, independent of Telegram and the outbox."""
from app.bot.catalog_screens import clip, one_line, units
from app.services.catalog import format_price
from app.services.requests import PRIORITY_NAMES, local_date, request_number

STATUS_HEADINGS = {
    'in_progress': '📞 Заявка принята в работу',
    'agreed': '📅 Заявка согласована',
    'performing': '🛠 Работы выполняются',
    'completed': '✅ Работы завершены',
    'rejected': '✖ Заявка отклонена',
}


def staff_message(r, reminder=False, *, heading_override=None):
    heading = '⏰ Заявка ожидает обработки' if reminder else '🆕 Новая заявка'
    if heading_override is not None:
        heading = heading_override
    fee = getattr(r, 'urgent_call_fee', None)
    lines = ['🔥 Феникс Сервис · Диспетчерская', '',
             f'{heading} № {request_number(r.id)}', '',
             f'Услуга: {one_line(r.service_name_snapshot)}',
             f'Приоритет: {PRIORITY_NAMES.get(r.priority, r.priority)}']
    if fee is not None:
        lines += [f'⚡ Внеочередной вызов: +{format_price(fee)}',
                  'Клиент выбрал платную опцию. Согласуйте изменение графика мастера.']
    elif r.priority == 'urgent':
        lines.append('Приоритет обработки диспетчером, без доплаты и гарантии внеочередного выезда.')
    lines += ['', '👤 Клиент', one_line(r.client_name_snapshot),
              f'Телефон: +{r.client_phone_snapshot}',
              f'Поступила: {local_date(r.created_at)} (UTC+3)']
    materials = getattr(r, 'materials', None)
    if materials:
        lines.append(f'📎 Сопроводительные материалы: {len(materials)} · в карточке заявки.')
    lines += ['', '📝 Комментарий: ']
    prefix = '\n'.join(lines)
    suffix = '\n\nОткройте заявку в веб-диспетчерской.'
    budget = 4096 - units(prefix + suffix)
    if units(r.comment) > budget:
        suffix = '\n\nПолный комментарий — в карточке заявки. Откройте заявку в веб-диспетчерской.'
        budget = 4096 - units(prefix + suffix)
    return prefix + clip(r.comment, budget) + suffix


def client_message(r, status_name, event, *, heading_override=None):
    if event == 'request.time_changed':
        heading = '📅 Изменено время оказания услуги'
    elif event == 'request.price_changed':
        heading = '💳 Изменена согласованная стоимость'
    else:
        heading = STATUS_HEADINGS.get(r.status_code, '🔔 Изменён статус заявки')
    if heading_override is not None:
        heading = heading_override
    lines = ['🔥 Феникс Сервис', '', f'{heading} № {request_number(r.id)}', '',
             f'Услуга: {one_line(r.service_name_snapshot)}', f'Статус: {one_line(status_name)}',
             '', '📅 Дата и время', 'Согласованное время: ' +
             (local_date(r.scheduled_at)+' (UTC+3)' if r.scheduled_at else 'уточняется'),
             '', '💳 Стоимость']
    if getattr(r, 'urgent_call_fee', None) is not None:
        lines.append(f'Выбран внеочередной вызов: +{format_price(r.urgent_call_fee)} (входит в согласуемую итоговую стоимость).')
    lines.append('Согласованная стоимость: '+format_price(r.agreed_price) if r.agreed_price is not None
                 else 'Итоговая стоимость: уточняется')
    if r.rejection_reason and r.status_code == 'rejected':
        lines += ['', 'Причина отказа: '+r.rejection_reason]
    lines += ['', 'Подробности — в разделе «Мои заявки».']
    return '\n'.join(lines)
