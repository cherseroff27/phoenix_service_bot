"""Presentation for public legal navigation; confirmation decisions remain version-bound."""
from app.bot.screens import Button, HOME_BUTTON, LegalAction as A, Screen
from app.services import legal

VIEW_ACTIONS = {'terms': A.TERMS, 'privacy': A.PRIVACY, 'consent': A.CONSENT}
MENU_BUTTON = Button('‹ Все документы', A.MENU)


def menu_screen(*, has_consent, registered, versions, notice=''):
    rows = []
    lines = ['📄 Правовая информация', '', 'Документы доступны без регистрации.', '']
    if notice:
        lines += [notice, '']
    for kind, title in legal.KINDS.items():
        number = versions.get(kind)
        lines.append(f'{title} · ' + (f'редакция №{number}' if number is not None else 'не опубликовано'))
        rows.append((Button(title, VIEW_ACTIONS[kind]),))
    lines += ['', 'Отдельное согласие добровольно. Отказ от него не препятствует оформлению заявки.']
    rows.append((Button('Мои подтверждения', A.STATUS),))
    if has_consent:
        rows.append((Button('Отозвать ранее данное согласие', A.WITHDRAW),))
    if registered:
        rows.append((HOME_BUTTON,))
    return Screen('legal.menu', '\n'.join(lines), tuple(rows))


def status_screen(content, *, registered):
    return Screen('legal.status', '📄 ' + content, ((MENU_BUTTON, HOME_BUTTON) if registered else (MENU_BUTTON,),))


def unavailable_screen():
    return Screen('legal.unavailable', 'Документ или действующее согласие не найдено.', ((MENU_BUTTON,),))
