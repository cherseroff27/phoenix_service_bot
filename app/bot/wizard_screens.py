"""Pure registration and request screen builders. No FSM or Telegram calls."""
from app.bot.screens import Button, Screen, WizardAction, WizardTarget as T, HOME_BUTTON
from app.bot.catalog_screens import units
from app.services import catalog, requests, urgent_call


def action(label, target, key):
    return Button(label, WizardAction(target, key))


def priority_screen(key, fee, name='', *, repeat=False, price='', notice=''):
    rows = [(action('🟢 Планово', T.ORDER_NORMAL, key),),
            (action('🔴 Срочно (без доплаты)', T.ORDER_URGENT, key),)]
    if fee is not None:
        rows.append((action(f'⚡ Внеочередной вызов +{catalog.format_price(fee)}', T.ORDER_PAID, key),))
    rows.append((action('‹ К истории' if repeat else '‹ К услуге', T.ORDER_BACK, key),))
    rows.append((action('✖ Отменить оформление', T.ORDER_CANCEL, key),))
    text = ('🔁 Повторный заказ' if repeat else '📝 Новая заявка') + '\nШаг 1 из 3 · Приоритет\n\n'
    if name:
        text += name + ('\nСтоимость по каталогу: ' + price if price else '') + '\n\n'
    if notice:
        text += notice + '\n\n'
    return Screen('order.priority', text + urgent_call.priority_text(fee), tuple(rows))


def comment_screen(key, draft, *, editing=False):
    choice = requests.PRIORITY_NAMES[draft['priority']]
    text = '📝 Оформление заявки\nШаг 2 из 3 · Описание задачи\n\n'
    if draft.get('service_name'):
        text += draft['service_name'] + '\n'
    text += f'Приоритет: {choice}\n'
    if draft.get('urgent_call_fee') is not None:
        text += urgent_call.fee_text(draft['urgent_call_fee']) + '\n'
    text += '\nОпишите задачу и пожелания по времени обычным сообщением. Адрес и итоговую стоимость диспетчер уточнит при связи с вами.'
    if editing:
        text += '\nОтправьте новый комментарий.'
    return Screen('order.comment', text, (
        (action('‹ Изменить приоритет', T.ORDER_PRIORITY, key),),
        (action('✖ Отменить оформление', T.ORDER_CANCEL, key),),
    ))


def confirmation_screen(key, service, draft, comment):
    text = ('📝 Оформление заявки\nШаг 3 из 3 · Проверьте заявку\n\n'
            f'Услуга: {service.name}\nПриоритет: {requests.PRIORITY_NAMES[draft["priority"]]}\n'
            f'Стоимость по каталогу: {catalog.format_price(service.price, service.price_unit)}\n'
            + (urgent_call.fee_text(draft['urgent_call_fee']) + '\n' if draft.get('urgent_call_fee') is not None else 'Платный внеочередной вызов: не выбран.\n')
            + 'Итоговую стоимость, включая выбранную доплату, согласует диспетчер.\n\nКомментарий:\n')
    # Never silently truncate a customer's comment. A long Unicode comment can
    # exceed Telegram's UTF-16 screen limit even when within 2000 characters.
    if units(text + comment) > 4096:
        text += 'Полный комментарий показан отдельным сообщением выше.'
    else:
        text += comment
    return Screen('order.confirm', text, (
        (action(f'📎 Фото и видео ({len(draft.get("materials", []))}/5)', T.ORDER_MATERIALS, key),),
        (action('✅ Подтвердить заявку', T.ORDER_CONFIRM, key),),
        (action('✏ Изменить комментарий', T.ORDER_COMMENT, key),),
        (action('‹ Изменить приоритет', T.ORDER_PRIORITY, key),),
        (action('✖ Отменить оформление', T.ORDER_CANCEL, key),),
    ))


def materials_screen(key, items):
    photos = sum(item['kind'] == 'photo' for item in items)
    videos = len(items) - photos
    text = ('📎 Сопроводительные материалы\n\n'
        'Пришлите фото или видео объекта, чтобы диспетчер мог оценить объём работ. '
        'Этот шаг необязателен. Отправляйте только нужные для заявки материалы, без лишних персональных данных и документов. '
        'Файлы передаются через Telegram и будут доступны уполномоченным сотрудникам в карточке заявки.\n\n'
        'До 5 файлов, до 20 МиБ каждый и 50 МиБ суммарно. Видео — MP4.\n'
        f'Прикреплено: {len(items)}/5 (фото: {photos}, видео: {videos}).\n\n'
        'Дождитесь сообщения о приёме всех файлов, затем нажмите «Готово» под последним сообщением.')
    rows = [(action('✅ Готово · к проверке заявки', T.ORDER_MATERIALS_DONE, key),)]
    if items:
        rows += [(action('Удалить последний файл', T.ORDER_MATERIALS_REMOVE, key),),
                 (action('Очистить вложения', T.ORDER_MATERIALS_CLEAR, key),)]
    rows.append((action('✖ Отменить оформление', T.ORDER_CANCEL, key),))
    return Screen('order.materials', text, tuple(rows))


def comment_separate(screen):
    return screen.text.endswith('Полный комментарий показан отдельным сообщением выше.')


def success_screen(number, name):
    return Screen('order.success', f'✅ Заявка № {number} оформлена!\n\nСтатус: {name}\nДиспетчер свяжется с вами для уточнения деталей.\n\nОтслеживайте статус в разделе «Мои заявки».', ((HOME_BUTTON,),))


def profile_screen(step, key, data):
    editing = data.get('editing', False)
    title = '✏ Изменение профиля' if editing else '🔥 Регистрация в сервисе «Феникс»'
    stop = (action('✖ Отмена', T.PROFILE_CANCEL, key),)
    if step == 'name':
        text = title + '\nШаг 1 из 3 · ФИО\n\n'
        if not editing:
            text += ('Для оформления заявок нужны имя и телефон. Эти данные используются для обработки обращений и связи с вами. Они сохраняются в системе и передаются уполномоченным сотрудникам.\n\n')
        if data.get('full_name'):
            text += 'Введено ранее: ' + data['full_name'] + '\n\n'
        text += 'Введите фамилию, имя и отчество (при наличии).'
        rows = (stop,)
    elif step == 'phone':
        text = title + '\nШаг 2 из 3 · Телефон\n\nФИО: ' + data['full_name'] + '\n\n'
        if data.get('phone'):
            text += 'Введено ранее: ' + data['phone'] + '\n\n'
        text += 'Введите номер в удобном формате: +79901234567, 79901234567, 89901234567 или 9901234567. Можно использовать пробелы, скобки и дефисы. Или отправьте свой контакт кнопкой клавиатуры.'
        rows = ((action('‹ Изменить ФИО', T.PROFILE_NAME, key),), stop)
    elif step == 'confirm':
        text = title + '\nШаг 3 из 3 · Проверьте данные\n\nФИО: ' + data['full_name'] + '\nТелефон: ' + data['phone'] + '\n\nПрофиль в нашей базе будет сохранён только после подтверждения.'
        rows = ((action('✅ Сохранить', T.PROFILE_CONFIRM, key),),
                (action('✏ Изменить ФИО', T.PROFILE_NAME, key),),
                (action('✏ Изменить телефон', T.PROFILE_PHONE, key),), stop)
    else:
        raise ValueError('Unknown profile step')
    return Screen('profile.' + step, text, rows)
