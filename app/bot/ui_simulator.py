"""Read-only scenario graph for the constructor. No real IDs, writes or Telegram calls.

All presentation comes from the same screen builders/registry as the editor.
Transitions are local simulator node IDs, never Telegram callback payloads.
"""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS

from app.bot import account_screens as account, wizard_screens as wizard
from app.bot.screens import (Screen, Button, HOME_BUTTON, Navigation, CatalogAction,
    CatalogTarget, WizardAction, WizardTarget as W, RequestAction, RequestTarget as R,
    LegalAction as L)
from app.bot.ui_config import validate_config
from app.bot.ui_registry import REGISTRY

NONCE = '0' * 32
PERSON = {'full_name': 'Иванов Иван Иванович', 'phone': '79900000000'}
SERVICE = NS(name='Генеральная уборка', price=Decimal('3500'), price_unit=None)
COMMENT = 'Пример описания задачи.'


def configured_sample(config, key, sample=None):
    from app.bot.ui_runtime import apply_screen
    from app.bot.screens import HOME
    return apply_screen(sample if sample is not None else HOME if key == 'home' else REGISTRY[key].sample, config)


def build_simulation(config, *, paid_enabled=True):
    config = validate_config(config)
    nodes = {}
    fee = Decimal('1500') if paid_enabled else None
    choices = ('normal', 'urgent', 'paid') if paid_enabled else ('normal', 'urgent')

    def add(node, key, sample=None, *, extra=(), context=None):
        screen = configured_sample(config, key, sample) if key else sample
        rows = [[{'text': b.text, 'next': destination(b.action, node, context)} for b in row]
                for row in screen.rows]
        nodes[node] = {'title': REGISTRY[key].title if key and key != 'home' else 'Главное меню' if key else 'Демонстрация',
                       'screen': key, 'text': screen.text, 'rows': rows,
                       'extra': [{'text': text, 'next': target} for text, target in extra]}

    def destination(action, node, context):
        if isinstance(action, Navigation):
            return {Navigation.HOME:'home', Navigation.CATALOG:'catalog.root', Navigation.REQUESTS:'requests.active',
                Navigation.PROFILE:'profile', Navigation.CONTACT:'contact', Navigation.LEGAL:'legal.menu',
                Navigation.EDIT_PROFILE:'edit.confirm'}[action]
        if isinstance(action, CatalogAction):
            return {CatalogTarget.ROOT:'catalog.root', CatalogTarget.CATEGORY:'catalog.services',
                    CatalogTarget.SERVICE:'catalog.service', CatalogTarget.ORDER:'order.new.priority'}[action.target]
        if isinstance(action, RequestAction):
            if action.target == R.LIST:
                return 'requests.history' if action.history else 'requests.active'
            if action.target == R.DETAIL:
                return 'requests.detail' if action.history else 'requests.detail.active'
            if action.target == R.REPEAT:
                return 'order.repeat.priority'
        if isinstance(action, L):
            return {L.MENU:'legal.menu', L.TERMS:'legal.terms', L.PRIVACY:'legal.privacy',
                    L.CONSENT:'legal.consent', L.STATUS:'legal.status', L.WITHDRAW:'legal.withdraw'}[action]
        if isinstance(action, WizardAction):
            t = action.target
            if t in (W.PROFILE_NAME, W.PROFILE_PHONE, W.PROFILE_CONFIRM, W.PROFILE_CANCEL):
                prefix = context or 'registration'
                if prefix == 'registration' and node == 'registration.confirm':
                    if t == W.PROFILE_NAME:
                        return 'registration.name.revise'
                    if t == W.PROFILE_PHONE:
                        return 'registration.phone.revise'
                if node == 'registration.phone.revise' and t == W.PROFILE_NAME:
                    return 'registration.name.revise'
                return {W.PROFILE_NAME:prefix+'.name', W.PROFILE_PHONE:prefix+'.phone',
                        W.PROFILE_CONFIRM:'profile', W.PROFILE_CANCEL:'profile' if prefix=='edit' else 'home'}[t]
            mode, choice, comment_saved = context
            prefix = 'order.' + mode
            if t in (W.ORDER_NORMAL, W.ORDER_URGENT, W.ORDER_PAID):
                return prefix + ('.confirm.' if comment_saved else '.comment.') + t.value
            if t == W.ORDER_MATERIALS:
                return prefix + '.materials.' + choice + ('.sample' if node.endswith('.sample') else '')
            if t == W.ORDER_MATERIALS_DONE:
                return prefix + '.confirm.' + choice + ('.sample' if node.endswith('.sample') else '')
            if t in (W.ORDER_MATERIALS_REMOVE, W.ORDER_MATERIALS_CLEAR):
                return prefix + '.materials.' + choice
            if t == W.ORDER_CONFIRM:
                return 'order.success'
            if t == W.ORDER_COMMENT:
                return prefix + '.comment.' + choice
            if t == W.ORDER_PRIORITY:
                return prefix + ('.priority.keep' if comment_saved else '.priority')
            if t == W.ORDER_BACK:
                return 'requests.history' if mode == 'repeat' else 'catalog.service'
            if t == W.ORDER_CANCEL:
                return 'home'
        raise ValueError(f'Unsupported simulator action at {node}')

    for key in ('home','contact','catalog.root','catalog.empty','catalog.services','catalog.service',
                'profile','requests.active','requests.history','requests.detail','legal.menu','legal.status','order.success'):
        add(key, key)
    # Sample active request uses the same information as the registered sample,
    # but no repeat action, and returns to the active list.
    active = NS(id=125, status_code='agreed', priority='urgent', service_name_snapshot=SERVICE.name,
        catalog_price_snapshot=SERVICE.price, catalog_price_unit_snapshot=None,
        agreed_price=Decimal('5000'), urgent_call_fee=Decimal('1500'),
        created_at=datetime(2026,12,7,10,tzinfo=timezone.utc),
        scheduled_at=datetime(2026,12,8,10,tzinfo=timezone.utc), comment=COMMENT)
    add('requests.detail.active','requests.detail',account.detail_screen(active,'Согласована',0,False,terminal=False))
    for prefix in ('registration', 'edit'):
        for step in ('name','phone','confirm'):
            data = dict(PERSON, editing=prefix=='edit')
            if prefix=='registration':
                if step=='name': data={}
                elif step=='phone': data={'full_name': PERSON['full_name']}
            sample = wizard.profile_screen(step, NONCE, data)
            extra = ()
            if step=='name': extra=(('Ввести тестовые ФИО',prefix+'.confirm' if prefix=='edit' else prefix+'.phone'),)
            if step=='phone': extra=(('Ввести тестовый телефон',prefix+'.confirm'),)
            add(prefix+'.'+step, 'profile.'+step, sample, extra=extra, context=prefix)
    for step, label in (('name','Ввести тестовые ФИО'),('phone','Ввести тестовый телефон')):
        add('registration.'+step+'.revise','profile.'+step,wizard.profile_screen(step,NONCE,PERSON),
            extra=((label,'registration.confirm'),),context='registration')
    for mode in ('new','repeat'):
        prefix = 'order.'+mode
        for keep in (False, True):
            node = prefix+'.priority'+('.keep' if keep else '')
            sample = wizard.priority_screen(NONCE, fee, SERVICE.name, repeat=mode=='repeat', price='3 500 ₽')
            add(node,'order.priority',sample,context=(mode,None,keep))
        for choice in choices:
            draft = {'priority':'urgent' if choice=='paid' else choice,
                     'urgent_call_fee':fee if choice=='paid' else None,'service_name':SERVICE.name}
            add(prefix+'.comment.'+choice,'order.comment',wizard.comment_screen(NONCE,draft),
                extra=(('Отправить тестовый комментарий',prefix+'.confirm.'+choice),),context=(mode,choice,False))
            add(prefix+'.confirm.'+choice,'order.confirm',wizard.confirmation_screen(NONCE,SERVICE,draft,COMMENT),
                context=(mode,choice,True))
            materials_node = prefix+'.materials.'+choice
            add(materials_node,'order.materials',wizard.materials_screen(NONCE,[]),
                extra=(('Прикрепить тестовое фото',materials_node+'.sample'),),context=(mode,choice,True))
            sample_materials = [{'kind':'photo'}]
            add(materials_node+'.sample','order.materials',wizard.materials_screen(NONCE,sample_materials),context=(mode,choice,True))
            add(prefix+'.confirm.'+choice+'.sample','order.confirm',
                wizard.confirmation_screen(NONCE,SERVICE,{**draft,'materials':sample_materials},COMMENT),context=(mode,choice,True))
    for kind, title in [('terms','Пользовательское соглашение'),('privacy','Политика обработки персональных данных'),
                        ('consent','Отдельное согласие'),('withdraw','Отзыв согласия')]:
        # These are deliberately NOT legal texts, consent forms or legal events.
        add('legal.'+kind,None,Screen('demo.legal',title+'\n\nДемонстрационный экран. Здесь настоящий бот покажет документ или запросит подтверждение. Юридических действий в симуляторе нет.',
            ((Button('‹ Все документы',L.MENU),HOME_BUTTON),)))
    return {'nodes': nodes, 'starts': {'home':'Главное меню', 'registration.name':'Первичная регистрация',
        'catalog.empty':'Пустой каталог', 'order.new.priority':'Оформление заявки',
        'requests.history':'История и повторный заказ', 'legal.menu':'Юридические документы'}}
