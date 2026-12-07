"""Initial admin-only draft editor; publication deliberately unavailable."""
import json

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import UploadFile
from starlette.concurrency import run_in_threadpool

from app.bot.ui_config import HOME_ACTIONS, LAYOUTS, UIConfigError, update_home, update_screen, screen_values, home_from_config, layout_name, update_contact_phone
from app.bot.ui_registry import REGISTRY
from app.bot.ui_simulator import build_simulation
from app.bot.ui_layout import compose, editor_spec
from app.bot.ui_runtime import apply_contact_phone
from app.services import bot_ui
from app.bot.ui_notification_config import NOTIFICATIONS, notification_heading, sample_notification, update_notification
from app.bot.ui_media import MEDIA_SLOTS, MAX_UPLOAD, media_bytes, update_media


def parse_composition(raw):
    if not isinstance(raw, str) or len(raw) > 4096:
        raise UIConfigError('Недопустимая компоновка.')
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise UIConfigError('Недопустимая компоновка.') from exc
    if type(value) is not list:
        raise UIConfigError('Недопустимая компоновка.')
    return value


def register_bot_ui_routes(app, render, current_employee, check_csrf):
    async def admin(request, session):
        employee = await current_employee(request, session)
        if employee is not None and employee.role != 'admin':
            raise HTTPException(403, 'Доступ запрещён.')
        return employee

    def page(request, employee, draft, *, error=None, saved=False, status_code=200):
        screen = home_from_config(draft.config)
        labels = {b.action.value: b.text for row in screen.rows for b in row}
        spec = {'home': True, 'groups': [[[b.action.value for b in row] for row in screen.rows]],
            'defaults': [[[a.value for a in row] for row in LAYOUTS['mixed']]],
            'presets': {name: [[a.value for a in row] for row in rows] for name, rows in LAYOUTS.items()},
            'fields': {a.value: a.value.split(':')[1] for a in HOME_ACTIONS},
            'labels': {'nav:catalog':'Каталог услуг','nav:requests':'Мои заявки','nav:profile':'Профиль','nav:contact':'Связь','nav:legal':'Документы'},
            'parts': [{'group': True}], 'lines': []}
        return render(request, 'bot_ui.html', employee=employee, draft=draft, screen=screen,
            labels=labels, spec=spec, media_slot="home", actions=HOME_ACTIONS, layout=layout_name(screen), registry=REGISTRY.values(), error=error, saved=saved, status_code=status_code)

    @app.get('/bot-ui')
    async def bot_ui_page(request: Request):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            return page(request, employee, await bot_ui.get_draft(session), saved=request.query_params.get('saved') == '1')

    @app.get('/bot-ui/simulator')
    async def bot_ui_simulator(request: Request):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            draft = await bot_ui.get_draft(session)
            graphs = {'paid': build_simulation(draft.config),
                      'free': build_simulation(draft.config, paid_enabled=False)}
            response = render(request, 'bot_ui_simulator.html', employee=employee, draft=draft, graphs=graphs, media_keys=list(draft.config.get("media", {})))
            response.headers['Cache-Control'] = 'no-store'
            return response

    def notification_page(request, employee, draft, key, *, error=None, status_code=200):
        return render(request, 'bot_ui_notifications.html', employee=employee, draft=draft,
            key=key, entries=NOTIFICATIONS, heading=notification_heading(draft.config, key),
            samples={mode: sample_notification(draft.config, key, mode) for mode in ('paid', 'urgent', 'normal')},
            registry=REGISTRY.values(), error=error, status_code=status_code)

    @app.get('/bot-ui/notifications')
    async def notification_index(request: Request, key: str = 'staff.created'):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            if key not in NOTIFICATIONS:
                raise HTTPException(404, 'Уведомление не найдено.')
            return notification_page(request, employee, await bot_ui.get_draft(session), key)

    @app.post('/bot-ui/notifications')
    async def notification_save(request: Request, csrf: str = Form(...), revision: int = Form(...),
                                key: str = Form(...), heading: str = Form('')):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            if key not in NOTIFICATIONS:
                raise HTTPException(404, 'Уведомление не найдено.')
            try:
                form = await request.form()
                if set(form) != {'csrf','revision','key','heading'} or any(len(form.getlist(k)) != 1 for k in form):
                    raise UIConfigError('Неизвестные, отсутствующие или повторные поля.')
                draft = await bot_ui.get_draft(session)
                config = update_notification(draft.config, key, heading)
                await bot_ui.save_draft(session, actor_id=employee.id, expected_revision=revision, config=config)
                await session.commit()
            except UIConfigError as exc:
                await session.rollback()
                employee = await admin(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                return notification_page(request, employee, await bot_ui.get_draft(session), key, error=str(exc), status_code=400)
        return RedirectResponse('/bot-ui/notifications?key=' + key, status_code=303)

    def media_page(request, employee, draft, *, error=None, status_code=200):
        return render(request, 'bot_ui_media.html', employee=employee, draft=draft, slots=MEDIA_SLOTS,
            registry=REGISTRY.values(), error=error, status_code=status_code)

    @app.get('/bot-ui/media')
    async def media_index(request: Request):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            return media_page(request, employee, await bot_ui.get_draft(session))

    @app.get('/bot-ui/media/{key}/{revision}')
    async def media_image(request: Request, key: str, revision: int):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            draft = await bot_ui.get_draft(session)
            item = draft.config.get('media', {}).get(key)
            if key not in MEDIA_SLOTS or revision != draft.revision or item is None:
                raise HTTPException(404, 'Изображение не найдено. Обновите черновик.')
            data = await run_in_threadpool(media_bytes, item)
            return Response(data, media_type='image/jpeg', headers={'Cache-Control':'no-store', 'Content-Disposition':'inline; filename="illustration.jpg"'})

    @app.post('/bot-ui/media/{key}')
    async def media_save(request: Request, key: str):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            if key not in MEDIA_SLOTS:
                raise HTTPException(404, 'Неизвестное место размещения изображения.')
            # Reject unbounded/chunked requests before parsing or spooling multipart data.
            length = request.headers.get('content-length', '')
            if not length.isascii() or not length.isdecimal() or len(length) > 10 or int(length) > MAX_UPLOAD + 65536:
                raise HTTPException(413, 'Размер запроса превышает допустимый лимит.')
            try:
                async with request.form(max_files=1, max_fields=3, max_part_size=8192) as form:
                    token = form.get('csrf', '')
                    check_csrf(request, token if isinstance(token, str) else '')
                    action = form.get('action')
                    fields = {'csrf','revision','action'}
                    if action == 'upload':
                        fields.add('image')
                    if action not in ('upload','remove') or set(form) != fields or any(len(form.getlist(k)) != 1 for k in form):
                        raise UIConfigError('Неизвестные, отсутствующие или повторные поля.')
                    revision = form.get('revision')
                    if type(revision) is not str or not revision.isascii() or not revision.isdecimal() or len(revision) > 18:
                        raise UIConfigError('Недопустимая версия черновика.')
                    raw = None
                    if action == 'upload':
                        upload = form.get('image')
                        if not isinstance(upload, UploadFile):
                            raise UIConfigError('Выберите изображение.')
                        raw = await upload.read(MAX_UPLOAD + 1)
                    draft = await bot_ui.get_draft(session)
                    config = await run_in_threadpool(update_media, draft.config, key, raw)
                    await bot_ui.save_draft(session, actor_id=employee.id, expected_revision=int(revision), config=config)
                    await session.commit()
            except UIConfigError as exc:
                await session.rollback()
                employee = await admin(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                return media_page(request, employee, await bot_ui.get_draft(session), error=str(exc), status_code=400)
        return RedirectResponse('/bot-ui/media', status_code=303)

    @app.post('/bot-ui')
    async def bot_ui_save(request: Request, csrf: str = Form(...), revision: int = Form(...),
                          screen_text: str = Form(''), layout: str = Form(...),
                          catalog: str = Form(''), requests: str = Form(''), profile: str = Form(''),
                          contact: str = Form(''), legal: str = Form(''), composition: str = Form('')):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            try:
                form = await request.form()
                expected = {'csrf', 'revision', 'screen_text', 'layout', 'catalog', 'requests', 'profile', 'contact', 'legal'}
                if set(form) not in (expected, expected | {'composition'}) or any(len(form.getlist(k)) != 1 for k in form):
                    raise UIConfigError('Неизвестные, отсутствующие или повторные поля.')
                current = await bot_ui.get_draft(session)
                config = update_home(current.config, screen_text, {'nav:catalog':catalog, 'nav:requests':requests,
                    'nav:profile':profile, 'nav:contact':contact, 'nav:legal':legal}, layout,
                    parse_composition(composition) if layout == 'custom' else None)
                await bot_ui.save_draft(session, actor_id=employee.id, expected_revision=revision, config=config)
                await session.commit()
            except UIConfigError as exc:
                await session.rollback()
                employee = await admin(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                return page(request, employee, await bot_ui.get_draft(session), error=str(exc), status_code=400)
        return RedirectResponse('/bot-ui?saved=1', status_code=303)

    def screen_page(request, employee, draft, entry, *, error=None, saved=False, status_code=200):
        values = screen_values(draft.config, entry.key)
        return render(request, 'bot_ui_screen.html', employee=employee, draft=draft, entry=entry,
            registry=REGISTRY.values(), values=values, media_slot=entry.key, spec=editor_spec(entry, draft.config),
            screen=apply_contact_phone(compose(entry, values, draft.config['screens'].get(entry.key, {}).get('composition')), draft.config),
            error=error, saved=saved, status_code=status_code)

    @app.get('/bot-ui/screens/{key}')
    async def bot_ui_screen_page(request: Request, key: str):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            entry = REGISTRY.get(key)
            if entry is None:
                raise HTTPException(404, 'Экран не найден.')
            return screen_page(request, employee, await bot_ui.get_draft(session), entry,
                saved=request.query_params.get('saved') == '1')

    @app.post('/bot-ui/screens/{key}')
    async def bot_ui_screen_save(request: Request, key: str, csrf: str = Form(...), revision: int = Form(...)):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            entry = REGISTRY.get(key)
            if entry is None:
                raise HTTPException(404, 'Экран не найден.')
            try:
                form = await request.form()
                expected = {'csrf', 'revision', *('field.' + field.id for field in entry.fields)}
                optional = {'composition'} | ({'contact_phone'} if key == 'contact' else set())
                if not expected <= set(form) <= expected | optional or any(len(form.getlist(k)) != 1 for k in form):
                    raise UIConfigError('Неизвестные, отсутствующие или повторные поля.')
                current = await bot_ui.get_draft(session)
                values = {field.id: form['field.' + field.id] for field in entry.fields}
                config = update_screen(current.config, key, values,
                    parse_composition(form['composition']) if 'composition' in form else None)
                if key == 'contact' and 'contact_phone' in form:
                    config = update_contact_phone(config, form['contact_phone'])
                await bot_ui.save_draft(session, actor_id=employee.id, expected_revision=revision, config=config)
                await session.commit()
            except UIConfigError as exc:
                await session.rollback()
                employee = await admin(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                return screen_page(request, employee, await bot_ui.get_draft(session), entry,
                    error=str(exc), status_code=400)
        return RedirectResponse('/bot-ui/screens/' + key + '?saved=1', status_code=303)

    @app.get('/bot-ui/versions')
    async def versions_page(request: Request, before: int | None = None, inspect: int | None = None):
        from app.services import bot_ui_versions as versions
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            if any(value is not None and not 0 < value < 2**63 for value in (before, inspect)):
                raise HTTPException(400, 'Недопустимый номер версии.')
            draft = await bot_ui.get_draft(session)
            selected = await versions.selected_id(session)
            rows, next_before = await versions.history(session, before)
            snapshot = None
            if inspect is not None:
                try:
                    version, config = await versions.get_version(session, inspect)
                    snapshot = (version.id, home_from_config(config), version.content_hash, config.get('contact_phone'))
                except UIConfigError as exc:
                    raise HTTPException(404, str(exc)) from exc
            response = render(request, 'bot_ui_versions.html', employee=employee, draft=draft,
                selected=selected, rows=rows, next_before=next_before, snapshot=snapshot,
                registry=REGISTRY.values())
            response.headers['Cache-Control'] = 'no-store'
            return response

    @app.post('/bot-ui/versions')
    async def versions_save(request: Request, csrf: str = Form(...), revision: int = Form(...),
                            selected: int = Form(...), action: str = Form(...),
                            confirm: str = Form(''), source: int | None = Form(None)):
        from app.services import bot_ui_versions as versions
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            form = await request.form()
            expected = {'csrf','revision','selected','action','confirm'} | ({'source'} if action == 'restore' else set())
            if set(form) != expected or any(len(form.getlist(k)) != 1 for k in form) or confirm != 'yes':
                raise HTTPException(400, 'Требуется явное подтверждение операции.')
            if not 0 <= selected < 2**63 or not 0 <= revision < 2**31 or (source is not None and not 0 < source < 2**63):
                raise HTTPException(400, 'Недопустимый номер версии.')
            try:
                await versions.select_version(session, actor_id=employee.id, expected_selected=selected,
                    expected_draft=revision, action=action, source_id=source)
                await session.commit()
            except UIConfigError as exc:
                await session.rollback()
                raise HTTPException(409, str(exc)) from exc
        return RedirectResponse('/bot-ui/versions', status_code=303)
