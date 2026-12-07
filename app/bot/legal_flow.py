"""Display immutable documents and handle separate, version-bound decisions."""
from uuid import uuid4
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove
from app.services import legal, legal_consents as consents


def markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t,d in row] for row in rows])


async def present(message, state, version, *, continuation='menu', withdraw=False):
    kind, number, vid, body = version.kind, version.number, version.id, version.body
    nonce = uuid4().hex
    actions = ([('Отозвать согласие', 'withdraw')] if withdraw else
               [( {'terms':'Принимаю соглашение','privacy':'Ознакомлен с политикой',
                   'consent':'Даю согласие'}[kind], 'acknowledge' if kind=='privacy' else 'accept'),
                ('Не согласен / отказаться', 'decline')])
    # Invalidate previous prompts before sending; only enable this prompt after full delivery.
    await state.update_data(legal_prompt=None)
    chunks = legal.telegram_chunks(body)
    for i, chunk in enumerate(chunks, 1):
        await message.answer(f'{legal.KINDS[kind]} · редакция №{number} · {i}/{len(chunks)}\n\n{chunk}', parse_mode=None)
    await state.update_data(legal_prompt={'nonce':nonce,'version_id':vid,'kind':kind,
                                         'actions':[a for _,a in actions], 'continuation':continuation})
    await message.answer('Выберите действие. Подтверждение относится только к показанной редакции.',
                         reply_markup=markup([[(label,f'legal:act:{nonce}:{action}')] for label,action in actions]))


async def require(message, state, session_factory, telegram_id, *, continuation='menu'):
    async with session_factory() as session:
        missing, pending = await consents.required_status(session, telegram_id)
    if not missing and pending is None:
        return True
    await state.clear()
    if missing:
        await message.answer('Необходимые документы пока не опубликованы. Новая регистрация и оформление новых заявок временно недоступны. Обратитесь в диспетчерскую. Уже созданные заявки доступны через /menu.', reply_markup=ReplyKeyboardRemove())
    else:
        await message.answer('Перед продолжением необходимо ознакомиться с актуальными документами.', reply_markup=ReplyKeyboardRemove())
        await present(message, state, pending, continuation=continuation)
    return False


async def show_menu(message, state, session_factory, telegram_id):
    await state.update_data(legal_prompt=None)
    async with session_factory() as session:
        active = await consents.active_consent(session, telegram_id)
        rows = [[(title,f'legal:view:{kind}')] for kind,title in legal.KINDS.items()]
        rows.append([('Мои подтверждения','legal:status')])
        if active is not None:
            rows.append([('Отозвать ранее данное согласие','legal:withdraw')])
    await message.answer('📄 Правовая информация\n\nДокументы доступны без регистрации. Отдельное согласие предоставляется добровольно. Отказ не препятствует оформлению заявок.', reply_markup=markup(rows))


async def status_text(session, telegram_id):
    lines = ['Мои подтверждения', '']
    for kind, title in legal.KINDS.items():
        version = await legal.current_version(session, kind)
        if version is None:
            lines.append(f'{title}: не опубликовано')
            continue
        event = await consents.latest_event(session, telegram_id, version.id)
        label = consents.LABELS[event.event_type] if event else 'нет подтверждения'
        lines.append(f'{title} · №{version.number}: {label}')
    active = await consents.active_consent(session, telegram_id)
    lines.append('\nПоследнее действующее отдельное согласие: ' +
                 (f'редакция №{active.number}' if active else 'нет'))
    return '\n'.join(lines)
