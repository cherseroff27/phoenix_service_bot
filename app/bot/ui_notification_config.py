"""Editable notification headings. Actual event data always comes from builders."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from app.bot.notification_screens import STATUS_HEADINGS, staff_message, client_message

# Stable IDs, not arbitrary event names or template code.
NOTIFICATIONS = {
    'staff.created': ('Диспетчер · новая заявка', '🆕 Новая заявка'),
    'staff.reminder': ('Диспетчер · напоминание', '⏰ Заявка ожидает обработки'),
    **{'client.' + status: ('Клиент · ' + title, title) for status, title in STATUS_HEADINGS.items()},
    'client.time_changed': ('Клиент · изменение времени', '📅 Изменено время оказания услуги'),
    'client.price_changed': ('Клиент · изменение стоимости', '💳 Изменена согласованная стоимость'),
}


def validate_notifications(data):
    from app.bot.ui_config import UIConfigError, _text
    if type(data) is not dict or not set(data) <= set(NOTIFICATIONS):
        raise UIConfigError('Неизвестные настройки уведомлений.')
    for heading in data.values():
        _text(heading, 120)


def notification_heading(config, key):
    return config.get('notifications', {}).get(key, NOTIFICATIONS[key][1])


def update_notification(config, key, heading):
    from app.bot.ui_config import validate_config, UIConfigError
    if key not in NOTIFICATIONS:
        raise UIConfigError('Неизвестное уведомление.')
    result = validate_config(config)
    result.setdefault('notifications', {})[key] = heading
    return validate_config(result)


def sample_notification(config, key, mode='paid'):
    if key not in NOTIFICATIONS or mode not in ('paid', 'urgent', 'normal'):
        raise ValueError('Unknown notification or sample mode')
    now = datetime(2026, 12, 7, 10, tzinfo=timezone.utc)
    status = key.split('.')[1] if key.startswith('client.') else 'new'
    if status in ('time_changed', 'price_changed'):
        status = 'agreed'
    r = SimpleNamespace(id=125, service_name_snapshot='Генеральная уборка',
        client_name_snapshot='Тестовый клиент', client_phone_snapshot='79900000000',
        comment='Демонстрационное описание задачи.', created_at=now, scheduled_at=now,
        agreed_price=Decimal('5000' if mode == 'paid' else '3500'),
        priority='normal' if mode == 'normal' else 'urgent',
        urgent_call_fee=Decimal('1500') if mode == 'paid' else None,
        status_code=status, rejection_reason='Пример причины отказа.' if status == 'rejected' else None)
    heading = notification_heading(config, key)
    if key.startswith('staff.'):
        return staff_message(r, key == 'staff.reminder', heading_override=heading)
    event = 'request.' + key.split('.')[1] if key.endswith(('time_changed','price_changed')) else 'request.status_changed'
    names = {'in_progress':'В работе','agreed':'Согласована','performing':'Выполняется','completed':'Завершена','rejected':'Отказ'}
    return client_message(r, names[status], event, heading_override=heading)
