"""Local dispatcher web application."""
import asyncio
import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from app.config import get_settings
from app.database.session import create_engine, create_session_factory
from app.services import dispatch, dispatch_actions, employees, catalog_admin, schedule, notification_links, web_auth, request_archive, urgent_call
from app.services.catalog import PAGE_SIZE as BOT_CATALOG_PAGE_SIZE, format_price
from app.services.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, hash_password, verify_password
from app.services.requests import ENTERPRISE_TZ, local_date, local_datetime_input, request_number

ROOT = Path(__file__).resolve().parent


def create_app(secret_key: str, *, session_factory=None, secure_cookie=False) -> FastAPI:
    if len(secret_key) < 32 or secret_key.startswith('replace_with'):
        raise ValueError('Set a random WEB_SECRET_KEY of at least 32 characters in .env')

    @asynccontextmanager
    async def lifespan(app):
        engine = None
        try:
            if session_factory is None:
                engine = create_engine()
                app.state.sessions = create_session_factory(engine)
            else:
                app.state.sessions = session_factory
            app.state.login_limiter = web_auth.LoginLimiter()
            app.state.password_slots = asyncio.Semaphore(2)
            app.state.dummy_hash = await run_in_threadpool(hash_password, secrets.token_hex(32))
            yield
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title='Феникс — Диспетчерская', lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=secret_key,
                       session_cookie='phoenix_staff', max_age=web_auth.SESSION_SECONDS,
                       same_site='lax', https_only=secure_cookie)
    app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')
    templates = Jinja2Templates(directory=ROOT / 'templates')
    templates.env.filters.update(local_date=local_date, local_datetime_input=local_datetime_input, money=format_price, request_number=request_number)
    templates.env.globals.update(min_password_length=MIN_PASSWORD_LENGTH, max_password_length=MAX_PASSWORD_LENGTH)
    templates.env.globals['priority_names'] = {'urgent': 'Срочно', 'normal': 'Планово'}

    def csrf_token(request):
        if 'csrf' not in request.session:
            request.session['csrf'] = secrets.token_urlsafe(32)
        return request.session['csrf']

    def check_csrf(request, token):
        expected = request.session.get('csrf', '')
        if not expected or not token or not hmac.compare_digest(expected.encode(), token.encode()):
            raise HTTPException(403, 'Недействительная форма. Обновите страницу.')

    def fingerprint(employee):
        # Staff edits revoke older sessions, including after deactivation/reactivation.
        updated_at = getattr(employee, 'updated_at', None)
        material = f'{employee.password_hash or ""}|{updated_at.isoformat() if updated_at else ""}'
        return hmac.new(secret_key.encode(), material.encode(), hashlib.sha256).hexdigest()

    async def current_employee(request, session):
        token = request.session.get('staff_token')
        staff_session = await web_auth.find_session(session, token)
        if staff_session is None:
            if token is not None or 'employee_id' in request.session:
                request.session.clear()
            return None
        employee = await dispatch.active_employee(session, staff_session.employee_id)
        if employee is None or not hmac.compare_digest(staff_session.fingerprint, fingerprint(employee)):
            request.session.clear()
            return None
        return employee

    def render(request, name, *, status_code=200, **context):
        return templates.TemplateResponse(request=request, name=name,
            context={'csrf': csrf_token(request), **context}, status_code=status_code)

    @app.middleware('http')
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response

    @app.get('/')
    async def index():
        return RedirectResponse('/requests', status_code=303)

    @app.get('/login')
    async def login_page(request: Request):
        async with app.state.sessions() as session:
            if await current_employee(request, session):
                return RedirectResponse('/requests', status_code=303)
        return render(request, 'login.html', error=None)

    @app.post('/login')
    async def login(request: Request, login: str = Form(...), password: str = Form(...), csrf: str = Form(...)):
        check_csrf(request, csrf)
        login = login.strip().lower()
        # Never trust a client-supplied forwarding header here. The server/proxy
        # must establish request.client from trusted sources only.
        ip = request.client.host if request.client else 'unknown'
        retry_after = app.state.login_limiter.reserve(ip, login)
        if retry_after:
            response = render(request, 'login.html', status_code=429,
                              error='Слишком много попыток входа. Повторите позднее.')
            response.headers['Retry-After'] = str(retry_after)
            return response
        async with app.state.password_slots:
            async with app.state.sessions() as session:
                employee = await dispatch.employee_by_login(session, login) if 1 <= len(login) <= 100 else None
                encoded = employee.password_hash if employee and employee.password_hash else app.state.dummy_hash
                valid = await run_in_threadpool(verify_password, password, encoded)
                if not employee or not valid:
                    return render(request, 'login.html', status_code=401, error='Неверный логин или пароль.')
                await web_auth.revoke_session(session, request.session.get('staff_token'))
                token = await web_auth.create_session(session, employee.id, fingerprint(employee))
                await session.commit()
        app.state.login_limiter.success(ip, login)
        request.session.clear()
        request.session['staff_token'] = token
        return RedirectResponse('/requests', status_code=303)

    @app.post('/logout')
    async def logout(request: Request, csrf: str = Form(...)):
        check_csrf(request, csrf)
        async with app.state.sessions() as session:
            await web_auth.revoke_session(session, request.session.get('staff_token'))
            await session.commit()
        request.session.clear()
        return RedirectResponse('/login', status_code=303)

    async def render_requests(request, session, employee, *, status='', priority='', q='', page=1, archive=False,
                              error=None, status_code=200):
        statuses = await dispatch.list_statuses(session)
        status = status if status in {s.code for s in statuses} else ''
        priority = priority if priority in ('urgent', 'normal') else ''
        q = q.strip()[:100]
        rows, total, page, pages = await dispatch.list_dispatch_requests(session, status=status, priority=priority, search=q, page=page, archived=archive)
        tokens = {} if archive else await request_archive.bulk_tokens(session, rows, statuses, employee)
        def page_url(n):
            return '/requests?' + urlencode(dict(status=status, priority=priority, q=q, page=n, archive=int(archive)))
        return render(request, 'requests.html', employee=employee, rows=rows, statuses=statuses,
                      selected_status=status, selected_priority=priority, q=q, total=total, archive=archive,
                      page=page, pages=pages, previous=page_url(page-1), following=page_url(page+1),
                      bulk_tokens=tokens, error=error, status_code=status_code)

    @app.get('/requests')
    async def requests_page(request: Request, status: str = '', priority: str = '', q: str = '', page: int = 1, archive: bool = False):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            return await render_requests(request, session, employee, status=status, priority=priority, q=q, page=page, archive=archive)

    @app.post('/requests/archive-bulk')
    async def archive_bulk(request: Request, csrf: str = Form(...), status: str = Form(''),
                           priority: str = Form(''), q: str = Form(''), page: int = Form(1)):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            try:
                form = await request.form()
                await request_archive.bulk_archive(session, actor_id=employee.id, selection=form.getlist('selected'))
                await session.commit()
            except dispatch_actions.DispatchError as exc:
                await session.rollback()
                employee = await current_employee(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                return await render_requests(request, session, employee, status=status, priority=priority, q=q,
                                             page=page, error=str(exc), status_code=exc.status_code)
        return RedirectResponse('/requests?' + urlencode(dict(status=status[:50], priority=priority[:20], q=q[:100], page=max(1, page))), status_code=303)

    async def render_detail(request, session, employee, request_id, *, error=None, status_code=200):
        row, history = await dispatch.request_detail(session, request_id)
        if row is None:
            raise HTTPException(404, 'Заявка не найдена')
        statuses = await dispatch.list_statuses(session)
        can_take, can_edit, targets = dispatch_actions.allowed_actions(row, employee, statuses)
        terminal = any(s.code == row[0].status_code and s.is_terminal for s in statuses)
        archive_history = await request_archive.history(session, request_id) if terminal else []
        can_archive = terminal and request_archive.can_manage(row[0], employee)
        return render(request, 'detail.html', employee=employee, row=row, history=history,
                      archive_history=archive_history, can_archive=can_archive,
                      can_take=can_take, can_edit=can_edit, targets=targets,
                      error=error, status_code=status_code, saved=request.query_params.get('saved') == '1')

    @app.get('/requests/{request_id}')
    async def detail_page(request: Request, request_id: int):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            if not 0 < request_id <= 2**63-1:
                raise HTTPException(404, 'Заявка не найдена')
            return await render_detail(request, session, employee, request_id)

    @app.post('/requests/{request_id}/action')
    async def request_action(request: Request, request_id: int, csrf: str = Form(...),
                             version: int = Form(...), action: str = Form(...),
                             target_status: str = Form(''), address: str = Form(''),
                             agreed_price: str = Form(''), internal_comment: str = Form(''),
                             rejection_reason: str = Form('')):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            if not 0 < request_id <= 2**63-1:
                raise HTTPException(404, 'Заявка не найдена')
            try:
                form = await request.form()
                scheduled_at = form.get('scheduled_at')
                if action in ('save', 'transition') and ('scheduled_date' in form or 'scheduled_time' in form):
                    date = form.get('scheduled_date', '')
                    time = form.get('scheduled_time', '')
                    if not isinstance(date, str) or not isinstance(time, str):
                        raise dispatch_actions.DispatchError('Укажите корректные дату и время оказания услуги.')
                    date, time = date.strip(), time.strip()
                    if bool(date) != bool(time):
                        raise dispatch_actions.DispatchError('Укажите и дату, и время либо оставьте оба поля пустыми.')
                    scheduled_at = f'{date}T{time}' if date else ''
                    # Validate here as well, using the same timezone/parser as the service.
                    dispatch_actions.parse_scheduled_at(scheduled_at)
                await dispatch_actions.apply_action(session, request_id=request_id, actor_id=employee.id,
                    expected_version=version, action=action, target_status=target_status,
                    address=address, agreed_price=agreed_price, internal_comment=internal_comment,
                    rejection_reason=rejection_reason,
                    scheduled_at=scheduled_at)
                await session.commit()
            except dispatch_actions.DispatchError as exc:
                await session.rollback()
                employee = await current_employee(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                if exc.status_code == 404:
                    raise HTTPException(404, str(exc)) from exc
                return await render_detail(request, session, employee, request_id,
                                           error=str(exc), status_code=exc.status_code)
        return RedirectResponse(f'/requests/{request_id}?saved=1', status_code=303)

    @app.post('/requests/{request_id}/archive')
    async def archive_action(request: Request, request_id: int, csrf: str = Form(...),
                             expected_event: int = Form(...), action: str = Form(...)):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            if not 0 < request_id <= 2**63-1:
                raise HTTPException(404, 'Заявка не найдена')
            try:
                await request_archive.change(session, request_id=request_id, actor_id=employee.id,
                    expected_event=expected_event, action=action)
                await session.commit()
            except dispatch_actions.DispatchError as exc:
                await session.rollback()
                employee = await current_employee(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                if exc.status_code == 404:
                    raise HTTPException(404, str(exc)) from exc
                return await render_detail(request, session, employee, request_id,
                    error=str(exc), status_code=exc.status_code)
        return RedirectResponse(f'/requests/{request_id}?saved=1', status_code=303)

    async def staff_actor(request, session):
        actor = await current_employee(request, session)
        if actor is not None and actor.role != 'admin':
            raise HTTPException(403, 'Доступ разрешён только администратору.')
        return actor

    @app.get('/employees')
    async def employees_page(request: Request, q: str = '', role: str = '', activity: str = '', page: int = 1):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            role = role if role in employees.ROLE_NAMES else ''
            activity = activity if activity in ('active', 'inactive') else ''
            q = q.strip()[:100]
            rows, total, page, pages = await employees.list_employees(session, search=q, role=role, activity=activity, page=page)
            def page_url(n):
                return '/employees?' + urlencode(dict(q=q, role=role, activity=activity, page=n))
            return render(request, 'employees.html', employee=actor, rows=rows, total=total,
                roles=employees.ROLE_NAMES, q=q, selected_role=role, activity=activity, page=page,
                pages=pages, previous=page_url(page-1), following=page_url(page+1))

    def staff_form(request, actor, *, target=None, role='dispatcher', error=None, status_code=200, values=None):
        if target is not None:
            role = target.role
        values = values if values is not None else ({'full_name': target.full_name, 'phone': target.phone or '',
            'specialization': target.specialization or '', 'login': target.login or ''} if target else {})
        return render(request, 'employee_form.html', employee=actor, target=target, role=role,
            roles=employees.ROLE_NAMES, values=values, error=error, status_code=status_code,
            saved=request.query_params.get('saved') == '1',
            editable=target is None or employees.can_edit(actor, target))

    @app.get('/employees/new')
    async def employee_new(request: Request, role: str = 'dispatcher'):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            if role not in employees.CREATABLE_ROLES:
                raise HTTPException(400, 'Недопустимая роль.')
            return staff_form(request, actor, role=role)

    @app.post('/employees/new')
    async def employee_create(request: Request, csrf: str = Form(...), role: str = Form(...),
        full_name: str = Form(...), phone: str = Form(''), specialization: str = Form(''),
        login: str = Form(''), password: str = Form(''), repeat_password: str = Form('')):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            values = dict(full_name=full_name, phone=phone, specialization=specialization, login=login)
            try:
                target = await employees.create_employee(session, actor_id=actor.id, role=role,
                    password=password, repeat_password=repeat_password, **values)
                target_id = target.id
                await session.commit()
            except employees.EmployeeError as exc:
                await session.rollback()
                actor = await staff_actor(request, session)
                if actor is None:
                    return RedirectResponse('/login', status_code=303)
                if exc.status_code == 403:
                    raise HTTPException(403, str(exc)) from exc
                return staff_form(request, actor, role=role if role in employees.CREATABLE_ROLES else 'dispatcher',
                    values=values, error=str(exc), status_code=exc.status_code)
        return RedirectResponse(f'/employees/{target_id}?saved=1', status_code=303)

    async def find_staff(session, employee_id):
        if not 0 < employee_id <= 2**63-1:
            raise HTTPException(404, 'Сотрудник не найден.')
        target = await employees.get_employee(session, employee_id)
        if target is None:
            raise HTTPException(404, 'Сотрудник не найден.')
        return target

    @app.post('/employees/{employee_id}/telegram')
    async def employee_telegram(request: Request, employee_id: int, csrf: str = Form(...),
            expected_updated_at: str = Form(...), operation: str = Form(...), code: str = Form('')):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            await find_staff(session, employee_id)
            try:
                if operation == 'unlink':
                    telegram_id = None
                elif operation == 'link':
                    token = get_settings().bot_token.get_secret_value().strip()
                    bot_id = token.split(':', 1)[0]
                    if not bot_id.isascii() or not bot_id.isdigit() or len(code) > 500:
                        raise employees.EmployeeError('Проверьте настройки бота и код привязки.')
                    telegram_id = notification_links.read_link_code(secret_key, code, int(bot_id))
                else:
                    raise employees.EmployeeError('Неизвестное действие.')
                await notification_links.set_staff_chat(session, actor_id=actor.id, employee_id=employee_id,
                    expected_updated_at=expected_updated_at, telegram_id=telegram_id)
                own = actor.id == employee_id
                await session.commit()
            except employees.EmployeeError as exc:
                await session.rollback()
                actor = await staff_actor(request, session)
                if actor is None:
                    return RedirectResponse('/login', status_code=303)
                if exc.status_code in (403,404):
                    raise HTTPException(exc.status_code, str(exc)) from exc
                target = await find_staff(session, employee_id)
                return staff_form(request, actor, target=target, error=str(exc), status_code=exc.status_code)
            if own:
                request.session.clear()
                return RedirectResponse('/login', status_code=303)
        return RedirectResponse(f'/employees/{employee_id}?saved=1', status_code=303)

    @app.get('/employees/{employee_id}')
    async def employee_page(request: Request, employee_id: int):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            target = await find_staff(session, employee_id)
            return staff_form(request, actor, target=target)

    @app.post('/employees/{employee_id}')
    async def employee_update(request: Request, employee_id: int, csrf: str = Form(...),
        expected_updated_at: str = Form(...), active: str = Form(...), full_name: str = Form(...),
        phone: str = Form(''), specialization: str = Form(''), login: str = Form(''),
        password: str = Form(''), repeat_password: str = Form('')):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            if active not in ('yes', 'no'):
                raise HTTPException(400, 'Недопустимый статус активности.')
            await find_staff(session, employee_id)
            try:
                await employees.edit_employee(session, actor_id=actor.id, employee_id=employee_id,
                    expected_updated_at=expected_updated_at, active=active == 'yes', full_name=full_name,
                    phone=phone, specialization=specialization, login=login, password=password, repeat_password=repeat_password)
                own_account_changed = actor.id == employee_id
                await session.commit()
            except employees.EmployeeError as exc:
                await session.rollback()
                actor = await staff_actor(request, session)
                if actor is None:
                    return RedirectResponse('/login', status_code=303)
                if exc.status_code in (403, 404):
                    raise HTTPException(exc.status_code, str(exc)) from exc
                target = await find_staff(session, employee_id)
                return staff_form(request, actor, target=target, error=str(exc), status_code=exc.status_code)
            if own_account_changed:
                request.session.clear()
                return RedirectResponse('/login', status_code=303)
        return RedirectResponse(f'/employees/{employee_id}?saved=1', status_code=303)

    def page_links(path, page, **params):
        return dict(previous=path + '?' + urlencode(dict(params, page=page-1)),
                    following=path + '?' + urlencode(dict(params, page=page+1)))

    @app.get('/catalog')
    async def catalog_page(request: Request, category_id: int = 0, q: str = '', page: int = 1):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            categories = await catalog_admin.list_categories(session)
            if category_id not in {c.id for c in categories}:
                category_id = 0
            q = q.strip()[:100]
            rows, total, page, pages = await catalog_admin.list_services(session, category_id=category_id, search=q, page=page)
            return render(request, 'catalog.html', employee=actor, categories=categories, rows=rows,
                total=total, page=page, pages=pages, category_id=category_id, q=q,
                **page_links('/catalog', page, category_id=category_id, q=q))

    async def render_catalog_order(request, session, actor, kind, category_id, *, error=None, status_code=200):
        categories = await catalog_admin.list_categories(session)
        category = next((c for c in categories if c.id == category_id), None)
        if kind == 'service' and category is None:
            raise HTTPException(404, 'Категория не найдена.')
        try:
            items = await catalog_admin.ordered_items(session, kind, category_id)
        except catalog_admin.DirectoryError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        return render(request, 'catalog_order.html', employee=actor, categories=categories,
            kind=kind, category_id=category_id, category=category, items=items,
            order_version=catalog_admin.order_version(items, kind, category_id), page_size=BOT_CATALOG_PAGE_SIZE,
            saved=request.query_params.get('saved') == '1' and not error,
            error=error, status_code=status_code)

    @app.get('/catalog/order')
    async def catalog_order(request: Request, kind: str = 'category', category_id: int = 0):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            return await render_catalog_order(request, session, actor, kind, category_id)

    @app.post('/catalog/order')
    async def catalog_order_save(request: Request, csrf: str = Form(...), kind: str = Form(...),
        category_id: int = Form(0), expected_version: str = Form(...), raw_order: str = Form(...)):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            try:
                await catalog_admin.reorder_items(session, actor_id=actor.id, kind=kind,
                    category_id=category_id, expected_version=expected_version, raw_order=raw_order)
                await session.commit()
            except catalog_admin.DirectoryError as exc:
                await session.rollback()
                if exc.status_code == 403:
                    raise HTTPException(403, str(exc)) from exc
                actor = await staff_actor(request, session)
                if actor is None:
                    return RedirectResponse('/login', status_code=303)
                return await render_catalog_order(request, session, actor, kind, category_id,
                    error=str(exc), status_code=exc.status_code)
        return RedirectResponse('/catalog/order?' + urlencode(dict(kind=kind, category_id=category_id, saved=1)), status_code=303)

    async def catalog_form(request, session, actor, kind, item_id, *, error=None, status_code=200, values=None):
        if kind not in ('category', 'service'):
            raise HTTPException(404)
        item = None
        if item_id is not None:
            if not 0 < item_id <= 2**63-1:
                raise HTTPException(404)
            item = await catalog_admin.get_item(session, kind, item_id)
            if item is None:
                raise HTTPException(404)
        if values is None:
            values = dict(name=item.name, sort_order=item.sort_order, active='yes' if item.is_active else 'no') if item else dict(sort_order=0, active='yes')
            if item and kind == 'service':
                values.update(description=item.description, price='' if item.price is None else str(item.price), price_unit=item.price_unit or '', category_id=item.category_id)
        return render(request, 'catalog_form.html', employee=actor, kind=kind, item=item,
            categories=await catalog_admin.list_categories(session) if kind == 'service' else [], values=values,
            error=error, status_code=status_code, saved=request.query_params.get('saved') == '1')

    @app.get('/catalog/{kind}/{item_key}')
    async def catalog_item(request: Request, kind: str, item_key: str):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            return await catalog_form(request, session, actor, kind, parse_item_key(item_key))

    def parse_item_key(key):
        if key == 'new':
            return None
        if not key.isascii() or not key.isdecimal() or len(key) > 19 or not 0 < int(key) <= 2**63-1:
            raise HTTPException(404)
        return int(key)

    @app.post('/catalog/{kind}/{item_key}')
    async def catalog_save(request: Request, kind: str, item_key: str, csrf: str = Form(...),
        name: str = Form(...), active: str = Form(...), sort_order: str = Form('0'),
        expected_updated_at: str = Form(''), category_id: int = Form(0), description: str = Form(''),
        price: str = Form(''), price_unit: str = Form('')):
        async with app.state.sessions() as session:
            actor = await staff_actor(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            item_id = parse_item_key(item_key)
            if kind not in ('category', 'service'):
                raise HTTPException(404)
            fields = dict(name=name, active=active, sort_order=sort_order, description=description, price=price, price_unit=price_unit)
            try:
                item = await catalog_admin.save_item(session, actor_id=actor.id, kind=kind, item_id=item_id,
                    expected_updated_at=expected_updated_at, category_id=category_id, **fields)
                saved_id = item.id
                await session.commit()
            except catalog_admin.DirectoryError as exc:
                await session.rollback()
                actor = await staff_actor(request, session)
                if actor is None:
                    return RedirectResponse('/login', status_code=303)
                if exc.status_code in (403,404):
                    raise HTTPException(exc.status_code, str(exc)) from exc
                return await catalog_form(request, session, actor, kind, item_id, error=str(exc),
                    status_code=exc.status_code, values=None if exc.status_code == 409 else dict(fields, category_id=category_id))
        return RedirectResponse(f'/catalog/{kind}/{saved_id}?saved=1', status_code=303)

    @app.get('/clients')
    async def clients_page(request: Request, q: str = '', page: int = 1):
        async with app.state.sessions() as session:
            actor = await current_employee(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            q = q.strip()[:100]
            rows, total, page, pages = await catalog_admin.list_clients(session, search=q, page=page)
            return render(request, 'clients.html', employee=actor, rows=rows, total=total, page=page, pages=pages, q=q,
                          **page_links('/clients', page, q=q))

    @app.get('/clients/{client_id}')
    async def client_page(request: Request, client_id: int, page: int = 1):
        async with app.state.sessions() as session:
            actor = await current_employee(request, session)
            if actor is None:
                return RedirectResponse('/login', status_code=303)
            if not 0 < client_id <= 2**63-1:
                raise HTTPException(404)
            client, rows, total, page, pages = await catalog_admin.client_detail(session, client_id, page)
            if client is None:
                raise HTTPException(404, 'Клиент не найден.')
            return render(request, 'client_detail.html', employee=actor, client=client, rows=rows, total=total,
                page=page, pages=pages, **page_links(f'/clients/{client_id}', page))

    async def render_assignments(request, session, employee, request_id, *, error=None, status_code=200):
        row, _ = await dispatch.request_detail(session, request_id)
        if row is None:
            raise HTTPException(404, 'Заявка не найдена.')
        r = row[0]
        statuses = await dispatch.list_statuses(session)
        current = next((status for status in statuses if status.code == r.status_code), None)
        editable = schedule.can_manage(r, employee, current)
        assignments = await schedule.request_appointments(session, request_id)
        executors = await schedule.list_executors(session) if editable else []
        start = r.scheduled_at
        try:
            suggested_end = local_datetime_input(start + timedelta(hours=1)) if start else ''
        except OverflowError:
            suggested_end = ''
        return render(request, 'assignments.html', employee=employee, row=row,
            editable=editable, assignments=assignments, executors=executors,
            suggested_start=local_datetime_input(start),
            suggested_end=suggested_end,
            error=error, status_code=status_code, saved=request.query_params.get('saved') == '1')

    @app.get('/requests/{request_id}/assignments')
    async def assignments_page(request: Request, request_id: int):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            if not 0 < request_id <= 2**63-1:
                raise HTTPException(404)
            return await render_assignments(request, session, employee, request_id)

    @app.post('/requests/{request_id}/assignments')
    async def assignment_action(request: Request, request_id: int, csrf: str = Form(...),
            version: int = Form(...), action: str = Form(...), appointment_id: int = Form(0),
            employee_id: int = Form(0), start_date: str = Form(''), start_time: str = Form(''),
            end_date: str = Form(''), end_time: str = Form('')):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            check_csrf(request, csrf)
            if not 0 < request_id <= 2**63-1:
                raise HTTPException(404)
            try:
                await schedule.apply_assignment(session, request_id=request_id, actor_id=employee.id,
                    expected_version=version, action=action, appointment_id=appointment_id,
                    employee_id=employee_id, start_date=start_date, start_time=start_time,
                    end_date=end_date, end_time=end_time)
                await session.commit()
            except dispatch_actions.DispatchError as exc:
                await session.rollback()
                employee = await current_employee(request, session)
                if employee is None:
                    return RedirectResponse('/login', status_code=303)
                if exc.status_code == 404:
                    raise HTTPException(404, str(exc)) from exc
                return await render_assignments(request, session, employee, request_id,
                    error=str(exc), status_code=exc.status_code)
        return RedirectResponse(f'/requests/{request_id}/assignments?saved=1', status_code=303)

    @app.get('/schedule')
    async def schedule_page(request: Request, day: str = '', employee_id: int = 0):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            try:
                selected = schedule.parse_day(day)
            except dispatch_actions.DispatchError as exc:
                raise HTTPException(400, str(exc)) from exc
            executors = await schedule.list_executors(session, active_only=False)
            if employee_id not in {e.id for e in executors}:
                employee_id = 0
            rows, pending = await schedule.day_schedule(session, selected, employee_id)
            def day_url(value):
                return '/schedule?' + urlencode(dict(day=value.isoformat(), employee_id=employee_id))
            return render(request, 'schedule.html', employee=employee, rows=rows, pending=pending,
                executors=executors, selected_employee=employee_id, day=selected.isoformat(),
                day_label=selected.strftime('%d.%m.%Y'), previous=day_url(selected-timedelta(days=1)),
                following=day_url(selected+timedelta(days=1)), today=day_url(datetime.now(ENTERPRISE_TZ).date()))

    @app.get('/urgent-call')
    async def urgent_call_page(request: Request):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            if employee.role != 'admin':
                raise HTTPException(403, 'Доступ запрещён.')
            settings = await urgent_call.get_settings(session)
            return render(request, 'urgent_call.html', employee=employee, settings=settings, saved=request.query_params.get('saved') == '1', error=None)

    @app.post('/urgent-call')
    async def urgent_call_save(request: Request, csrf: str = Form(...), revision: int = Form(...), fee: str = Form('')):
        async with app.state.sessions() as session:
            employee = await current_employee(request, session)
            if employee is None:
                return RedirectResponse('/login', status_code=303)
            if employee.role != 'admin':
                raise HTTPException(403, 'Доступ запрещён.')
            check_csrf(request, csrf)
            try:
                await urgent_call.save_settings(session, actor_id=employee.id, expected_revision=revision, raw_fee=fee)
                await session.commit()
            except urgent_call.UrgentCallError as exc:
                await session.rollback()
                employee = await current_employee(request, session)
                if employee is None or employee.role != 'admin':
                    raise HTTPException(403, 'Доступ запрещён.')
                settings = await urgent_call.get_settings(session)
                return render(request, 'urgent_call.html', employee=employee, settings=settings, error=str(exc), saved=False, status_code=400)
        return RedirectResponse('/urgent-call?saved=1', status_code=303)

    from app.web.bot_ui_routes import register_bot_ui_routes
    register_bot_ui_routes(app, render, current_employee, check_csrf)

    from app.web.legal_routes import register_legal_routes
    register_legal_routes(app, templates, render, current_employee, check_csrf)
    return app


def main():
    import uvicorn
    settings = get_settings()
    if settings.web_host not in ('127.0.0.1', 'localhost', '::1'):
        raise RuntimeError('Web application is local only; use WEB_HOST=127.0.0.1')
    logging.basicConfig(level=logging.INFO)
    # Disable HTTP access logs: search parameters can contain names and phone numbers.
    uvicorn.run(create_app(settings.web_secret_key.get_secret_value()),
                host=settings.web_host, port=settings.web_port, access_log=False)


if __name__ == '__main__':
    main()
