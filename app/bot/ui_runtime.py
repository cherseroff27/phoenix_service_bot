"""Presentation-only runtime. One immutable-by-convention snapshot per interaction.

Never derive actions from labels or replace dynamic text by searching for substrings.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
import logging

from app.bot.screens import Button, Screen, HOME, CatalogAction, WizardAction, RequestAction, CONTACT_UNSET

log = logging.getLogger(__name__)
_current = ContextVar('phoenix_ui_snapshot', default=None)


@contextmanager
def use_config(config):
    token = _current.set(config)
    try:
        yield
    finally:
        _current.reset(token)


def configured_heading(key):
    config = _current.get()
    return config.get('notifications', {}).get(key) if config else None


def configured_media(key):
    config = _current.get()
    if config:
        item = config.get('media', {}).get(key)
        if item is not None:
            from app.bot.ui_media import media_bytes
            return media_bytes(item)
    return None


def signature(action):
    # IDs, nonces and pages stay on the actual button, never on sample actions.
    if isinstance(action, (CatalogAction, WizardAction)):
        return type(action), action.target
    if isinstance(action, RequestAction):
        return type(action), action.target
    return type(action), action


def text_ranges(screen, entry):
    """Only explicit builder-provided spans and known static first/last lines."""
    if screen.text_slots:
        return screen.text_slots
    ranges = []
    for f in entry.fields:
        if f.kind != 'text':
            continue
        # Registration prompt and success hint are always the final static line.
        if (screen.key, f.id) in {('profile.name','prompt'), ('order.success','hint'),
                                    ('catalog.services','prompt'), ('catalog.empty','empty')}:
            start = len(screen.text) - len(f.default)
            if start >= 0 and screen.text.endswith('\n'+f.default):
                ranges.append((f.id, start, len(screen.text)))
        elif (screen.key, f.id) == ('catalog.root', 'prompt'):
            prefix = '📋 Каталог услуг\n\n'
            if screen.text.startswith(prefix + f.default + '\n'):
                ranges.append((f.id, len(prefix), len(prefix)+len(f.default)))
        elif f.id == 'heading' and screen.text.startswith(f.default+'\n'):
            ranges.append((f.id, 0, len(f.default)))
    return tuple(ranges)


def _text(screen, entry, values):
    text = screen.text
    fields = {f.id:f for f in entry.fields if f.kind == 'text'}
    for slot, start, end in sorted(text_ranges(screen, entry), key=lambda r:r[1], reverse=True):
        if slot in fields and screen.text[start:end] == fields[slot].default:
            text = text[:start] + values[slot] + text[end:]
    # Never truncate a customer's comment or mandatory terms to fit a style.
    return text if len(text.encode('utf-16-le'))//2 <= 4096 else screen.text


def _rows(screen, entry, values, layout):
    fields = {f.default:f.id for f in entry.fields if f.kind == 'button'}
    sample = {(b.text, signature(b.action)):fields[b.text]
              for row in entry.sample.rows for b in row if b.text in fields}
    def slot(b):
        return sample.get((b.text, signature(b.action)))
    def rename(b):
        key = slot(b)
        return Button(values[key], b.action) if key is not None else b
    renamed = tuple(tuple(rename(b) for b in row) for row in screen.rows)
    if layout is None:
        return renamed
    # Discover runs of editable-only rows on the actual variant. Mixed rows
    # with a protected control remain fixed, even if some labels are editable.
    parts = []
    for original, row in zip(screen.rows, renamed):
        ids = [slot(b) for b in original]
        if all(ids):
            if not parts or 'group' not in parts[-1]:
                parts.append({'group':{}})
            parts[-1]['group'].update(zip(ids, row))
        else:
            parts.append({'fixed':row})
    groups = [part['group'] for part in parts if 'group' in part]
    if len(groups) != len(layout):
        return renamed
    result = []
    layouts = iter(layout)
    for part in parts:
        if 'fixed' in part:
            result.append(part['fixed'])
            continue
        group = part['group']
        projected = [tuple(group[k] for k in row if k in group) for row in next(layouts)]
        projected = [row for row in projected if row]
        if {b.action.value for row in projected for b in row} != {b.action.value for b in group.values()}:
            return renamed
        result.extend(projected)
    if len(result) > 8:
        return renamed
    return tuple(result)


def apply_contact_phone(screen, config):
    """Replace only the dedicated static contact line, never arbitrary text."""
    phone = config.get('contact_phone')
    if screen.key == 'contact' and phone and screen.text.endswith('\n'+CONTACT_UNSET):
        import re
        if type(phone) is str and re.fullmatch(r'\+7[0-9]{10}', phone):
            text = screen.text[:-len(CONTACT_UNSET)] + 'Телефон диспетчерской: ' + phone
            if len(text.encode('utf-16-le')) // 2 <= 4096:
                return replace(screen, text=text)
    return screen


def apply_screen(screen, config):
    if not config:
        return screen
    from app.bot.ui_config import home_from_config
    from app.bot.ui_registry import REGISTRY
    try:
        if screen.key == 'home':
            # A registration success may prepend a notice to the original home.
            if not screen.text.endswith(HOME.text):
                return screen
            configured = home_from_config(config)
            prefix = screen.text[:-len(HOME.text)]
            text = prefix + configured.text
            if len(text.encode('utf-16-le'))//2 > 4096:
                text = screen.text
            return Screen('home', text, configured.rows)
        data = config['screens'].get(screen.key)
        if data is None or screen.key not in REGISTRY:
            return apply_contact_phone(screen, config)
        entry = REGISTRY[screen.key]
        values = data['fields']
        result = Screen(screen.key, _text(screen, entry, values),
                        _rows(screen, entry, values, data.get('composition')))
        # Defence in depth: preserve the exact payload set, including dynamic IDs.
        if sorted(b.action.value for row in result.rows for b in row) != sorted(b.action.value for row in screen.rows for b in row):
            return screen
        return apply_contact_phone(result, config)
    except (ValueError, KeyError, TypeError):
        log.warning('Invalid UI presentation; using standard screen')
        return screen


def present(screen):
    return apply_screen(screen, _current.get())
