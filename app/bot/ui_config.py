"""Versioned data-only constructor schema. No Telegram, database or template execution."""
from copy import deepcopy
import re
from unicodedata import category

from app.bot.screens import Button, HOME, Navigation, Screen

SCHEMA_VERSION = 1
HOME_ACTIONS = tuple(button.action for row in HOME.rows for button in row)
LAYOUTS = {
    'mixed': tuple(tuple(button.action for button in row) for row in HOME.rows),
    'single': tuple((action,) for action in HOME_ACTIONS),
    'double': tuple(HOME_ACTIONS[i:i+2] for i in range(0, len(HOME_ACTIONS), 2)),
}


class UIConfigError(ValueError):
    pass


def _keys(value, expected):
    if type(value) is not dict or set(value) != set(expected):
        raise UIConfigError('Неизвестная или неполная структура настроек.')


def _text(value, limit, *, multiline=False):
    if type(value) is not str or not value.strip():
        raise UIConfigError('Текст не может быть пустым.')
    if any(category(c) in ('Cc', 'Cs') and not (multiline and c == '\n') for c in value):
        raise UIConfigError('Текст содержит недопустимые управляющие символы.')
    if len(value.encode('utf-16-le')) // 2 > limit:
        raise UIConfigError(f'Текст превышает ограничение {limit} символов UTF-16.')
    return value


def default_config():
    return {'schema_version': SCHEMA_VERSION, 'screens': {'home': {
        'text': HOME.text, 'rows': [[{'action': b.action.value, 'text': b.text} for b in row] for row in HOME.rows],
    }}}


def home_from_config(config):
    if type(config) is not dict or not {'schema_version', 'screens'} <= set(config) <= {'schema_version', 'screens', 'notifications', 'media', 'contact_phone'}:
        raise UIConfigError('Неизвестная или неполная структура настроек.')
    if type(config['schema_version']) is not int or config['schema_version'] != SCHEMA_VERSION:
        raise UIConfigError('Неподдерживаемая версия схемы оформления.')
    from app.bot.ui_registry import REGISTRY
    if type(config['screens']) is not dict or 'home' not in config['screens'] or not set(config['screens']) <= {'home', *REGISTRY}:
        raise UIConfigError('Неизвестный или отсутствующий экран.')
    data = config['screens']['home']
    _keys(data, ('text', 'rows'))
    text = _text(data['text'], 4096, multiline=True)
    if type(data['rows']) is not list or not 1 <= len(data['rows']) <= 5:
        raise UIConfigError('Допустимо от одной до пяти строк кнопок.')
    rows, seen = [], set()
    for row in data['rows']:
        if type(row) is not list or not 1 <= len(row) <= 3:
            raise UIConfigError('В строке должно быть от одной до трёх кнопок.')
        buttons = []
        for item in row:
            _keys(item, ('action', 'text'))
            raw = item['action']
            if type(raw) is not str or raw not in {a.value for a in HOME_ACTIONS} or raw in seen:
                raise UIConfigError('Недопустимое или повторное действие кнопки.')
            seen.add(raw)
            buttons.append(Button(_text(item['text'], 64), Navigation(raw)))
        rows.append(tuple(buttons))
    if seen != {a.value for a in HOME_ACTIONS}:
        raise UIConfigError('Все обязательные кнопки главного меню должны присутствовать.')
    return Screen('home', text, tuple(rows))


def validate_config(config):
    from app.bot.ui_registry import REGISTRY
    from app.bot.ui_layout import compose
    home_from_config(config)
    if 'contact_phone' in config:
        phone = config['contact_phone']
        if type(phone) is not str or not re.fullmatch(r'\+7[0-9]{10}', phone):
            raise UIConfigError('Недопустимый номер диспетчерской.')
    if 'notifications' in config:
        from app.bot.ui_notification_config import validate_notifications
        validate_notifications(config['notifications'])
    if 'media' in config:
        from app.bot.ui_media import validate_media
        validate_media(config['media'])
    for key, data in config['screens'].items():
        if key == 'home':
            continue
        entry = REGISTRY[key]
        if type(data) is not dict or set(data) not in ({'fields'}, {'fields', 'composition'}):
            raise UIConfigError('Неизвестная или неполная структура настроек.')
        _keys(data['fields'], (f.id for f in entry.fields))
        for field in entry.fields:
            _text(data['fields'][field.id], field.limit)
        try:
            if 'composition' in data and data['composition'] is None:
                raise UIConfigError('Недопустимая компоновка.')
            compose(entry, data['fields'], data.get('composition'))
        except ValueError as exc:
            raise UIConfigError('Оформление превышает ограничения экрана.') from exc
    return deepcopy(config)


def form_config(text, labels, layout):
    if type(layout) is not str or layout not in LAYOUTS:
        raise UIConfigError('Неизвестное расположение кнопок.')
    _keys(labels, (a.value for a in HOME_ACTIONS))
    return validate_config({'schema_version': SCHEMA_VERSION, 'screens': {'home': {
        'text': text.replace('\r\n', '\n') if isinstance(text, str) else text,
        'rows': [[{'action': a.value, 'text': labels[a.value]} for a in row] for row in LAYOUTS[layout]],
    }}})


def layout_name(screen):
    actions = tuple(tuple(b.action for b in row) for row in screen.rows)
    return next((key for key, rows in LAYOUTS.items() if rows == actions), 'custom')


def screen_values(config, key):
    from app.bot.ui_registry import REGISTRY, defaults
    if key not in REGISTRY:
        raise UIConfigError('Неизвестный экран.')
    return deepcopy(config['screens'].get(key, {'fields': defaults(REGISTRY[key])})['fields'])


def update_screen(config, key, values, composition=None):
    from app.bot.ui_registry import REGISTRY
    if key not in REGISTRY:
        raise UIConfigError('Неизвестный экран.')
    result = validate_config(config)
    previous = result['screens'].get(key, {})
    result['screens'][key] = {'fields': values}
    if composition is not None:
        result['screens'][key]['composition'] = composition
    elif 'composition' in previous:
        result['screens'][key]['composition'] = previous['composition']
    return validate_config(result)


def update_home(config, text, labels, layout, composition=None):
    result = validate_config(config)
    if layout == 'custom':
        from app.bot.ui_layout import validate_rows
        _keys(labels, (a.value for a in HOME_ACTIONS))
        validate_rows(composition, list(labels))
        result['screens']['home'] = {'text': text.replace('\r\n', '\n'), 'rows': [
            [{'action': a, 'text': labels[a]} for a in row] for row in composition]}
    else:
        result['screens']['home'] = form_config(text, labels, layout)['screens']['home']
    return validate_config(result)


def update_contact_phone(config, value):
    """Optional public service number; do not borrow a client or legal contact."""
    from app.services.users import validate_phone
    result = validate_config(config)
    if type(value) is not str or len(value) > 64:
        raise UIConfigError('Недопустимый номер диспетчерской.')
    if not value.strip():
        result.pop('contact_phone', None)
    else:
        try:
            result['contact_phone'] = '+' + validate_phone(value)
        except ValueError as exc:
            raise UIConfigError(str(exc)) from exc
    return validate_config(result)
