"""Presentation-only composition for declared, contiguous editable button rows."""
from app.bot.screens import Button, Screen, CONTACT_UNSET


def parts(entry):
    """Protected/mixed rows stay intact; editable runs use stable slot IDs."""
    slots = {f.default: f.id for f in entry.fields if f.kind == 'button'}
    result = []
    for row in entry.sample.rows:
        ids = [slots.get(b.text) for b in row]
        if all(ids):
            if result and 'group' in result[-1]:
                result[-1]['group'].append(ids)
            else:
                result.append({'group': [ids]})
        else:
            result.append({'fixed': row})
    return result


def default_composition(entry):
    return [p['group'] for p in parts(entry) if 'group' in p]


def validate_rows(rows, expected):
    from app.bot.ui_config import UIConfigError
    if type(rows) is not list or not 1 <= len(rows) <= len(expected):
        raise UIConfigError('Недопустимое количество строк кнопок.')
    seen = []
    for row in rows:
        if type(row) is not list or not 1 <= len(row) <= 3:
            raise UIConfigError('В строке должно быть от одной до трёх кнопок.')
        for slot in row:
            if type(slot) is not str or slot not in expected or slot in seen:
                raise UIConfigError('Недопустимая или повторная кнопка.')
            seen.append(slot)
    if set(seen) != set(expected):
        raise UIConfigError('Нельзя удалять обязательные кнопки.')
    return rows


def validate_composition(entry, composition):
    from app.bot.ui_config import UIConfigError
    original = default_composition(entry)
    if type(composition) is not list or len(composition) != len(original):
        raise UIConfigError('Недопустимая структура групп кнопок.')
    for rows, expected in zip(composition, original):
        validate_rows(rows, [key for row in expected for key in row])
    return composition


def compose(entry, values, composition=None):
    """Render sample only. No sample callback strings stored in configuration."""
    from app.bot.ui_registry import preview
    if composition is None:
        return preview(entry, values)
    validate_composition(entry, composition)
    sample = preview(entry, values)
    slots = {f.default: f.id for f in entry.fields if f.kind == 'button'}
    by_id = {slots[b.text]: Button(values[slots[b.text]], b.action)
             for row in entry.sample.rows for b in row if b.text in slots}
    rows = []
    groups = iter(composition)
    for part in parts(entry):
        if 'group' in part:
            rows.extend(tuple(by_id[slot] for slot in row) for row in next(groups))
        else:
            rows.append(tuple(by_id[slots[b.text]] if b.text in slots else b for b in part['fixed']))
    return Screen(sample.key, sample.text, tuple(rows))


def editor_spec(entry, config):
    slots = {f.default: f.id for f in entry.fields if f.kind == 'button'}
    texts = {f.default: f.id for f in entry.fields if f.kind == 'text'}
    original = default_composition(entry)
    composition = config['screens'].get(entry.key, {}).get('composition', original)
    return {
        'home': False, 'groups': composition, 'defaults': original,
        'lines': [{'phone': True, 'text': CONTACT_UNSET} if entry.key == 'contact' and line == CONTACT_UNSET else
                  {'field': 'field.'+texts[line]} if line in texts else {'text': line}
                  for line in entry.sample.text.split('\n')],
        'parts': [{'group': True} if 'group' in p else {'fixed': [
            {'field': 'field.'+slots[b.text]} if b.text in slots else {'text': b.text} for b in p['fixed']]}
            for p in parts(entry)],
        'fields': {f.id: 'field.'+f.id for f in entry.fields if f.kind == 'button'},
        'labels': {f.id: f.label for f in entry.fields if f.kind == 'button'},
    }
