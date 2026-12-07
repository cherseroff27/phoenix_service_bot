"""Administration and public read-only legal documents."""
from dataclasses import dataclass
import csv
import io

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.services import legal, legal_consents as consents


@dataclass(frozen=True)
class StaffView:
    """Loaded scalar values only: safe to render after transaction rollback."""
    id: int
    full_name: str
    role: str


def register_legal_routes(app, templates, render, current_employee, check_csrf):
    async def admin(request, session):
        employee = await current_employee(request, session)
        if employee is not None and employee.role != 'admin':
            raise HTTPException(403, 'Доступ разрешён только администратору.')
        if employee is None:
            return None
        return StaffView(employee.id, employee.full_name, employee.role)

    def kind_or_404(kind):
        if kind not in legal.KINDS:
            raise HTTPException(404, 'Документ не найден.')
        return kind

    def login_redirect():
        return RedirectResponse('/login', status_code=303)

    async def render_documents(request, session, employee, *, error=None, status_code=200):
        company, _ = await legal.company_data(session)
        rows = [(kind, title, await legal.current_version(session, kind)) for kind, title in legal.KINDS.items()]
        return render(request, 'legal_admin.html', employee=employee, company=company, rows=rows,
                      activation=await legal.activation_preview(session), error=error,
                      status_code=status_code)

    @app.get('/documents')
    async def documents(request: Request):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            return await render_documents(request, session, employee)

    @app.post('/documents/activate')
    async def activate(request: Request, csrf: str=Form(...), expected_token: str=Form(...), confirmed: str=Form('')):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            check_csrf(request, csrf)
            try:
                await legal.activate_enforcement(session, employee.id, expected_token, confirmed)
                await session.commit()
            except legal.LegalError as exc:
                await session.rollback()
                return await render_documents(request, session, employee, error=str(exc), status_code=exc.status_code)
            return RedirectResponse('/documents', status_code=303)

    @app.get('/documents/company')
    async def company_page(request: Request):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            values, revision = await legal.company_data(session)
            return render(request, 'legal_company.html', employee=employee, fields=legal.FIELDS,
                          values=values, revision=revision, saved=request.query_params.get('saved')=='1')

    @app.post('/documents/company')
    async def company_save(request: Request, csrf: str=Form(...), revision: int=Form(...)):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            check_csrf(request, csrf)
            form = await request.form()
            values = {key: form.get(key, '') for key in legal.FIELDS}
            try:
                await legal.save_company(session, employee.id, values, revision)
                await session.commit()
            except legal.LegalError as exc:
                await session.rollback()
                # Retain the submitted revision: never silently overwrite concurrent edits.
                return render(request, 'legal_company.html', employee=employee, fields=legal.FIELDS,
                              values=values, revision=revision, error=str(exc), status_code=exc.status_code)
            return RedirectResponse('/documents/company?saved=1', status_code=303)

    @app.get('/documents/events')
    async def event_registry(request: Request, telegram_id: str = '', before: int | None = None, export: str = ''):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            if telegram_id and (not telegram_id.isascii() or not telegram_id.isdecimal() or
                                len(telegram_id)>19 or not 0<int(telegram_id)<=2**63-1):
                raise HTTPException(400, 'Введите корректный Telegram ID.')
            if before is not None and not 0<before<=2**63-1:
                raise HTTPException(400, 'Некорректная страница.')
            rows = await consents.registry(session, int(telegram_id) if telegram_id else None, before, limit=51)
            if export == 'csv':
                output = io.StringIO(newline='')
                writer = csv.writer(output, delimiter=';')
                writer.writerow(['event_id','telegram_id','document_type','revision','sha256','event','method','created_at'])
                for event, version, _ in rows[:50]:
                    writer.writerow([event.id,event.telegram_id,version.kind,version.number,version.content_hash,event.event_type,event.method,event.created_at.isoformat()])
                return Response('\ufeff'+output.getvalue(), media_type='text/csv', headers={'Content-Disposition':'attachment; filename="legal-events.csv"', 'Cache-Control':'no-store'})
            return render(request, 'legal_events.html', employee=employee, rows=rows[:50],
                          next_before=rows[49][0].id if len(rows)>50 else None,
                          telegram_id=telegram_id, before=before, kinds=legal.KINDS, labels=consents.LABELS)

    @app.get('/documents/{kind}')
    async def draft_page(request: Request, kind: str):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            kind_or_404(kind)
            draft = await legal.draft_data(session, kind)
            versions = await legal.history(session, kind)
            return render(request, 'legal_editor.html', employee=employee, draft=draft, title=legal.KINDS[kind],
                          fields=legal.FIELDS, versions=versions)

    @app.post('/documents/{kind}')
    async def draft_save(request: Request, kind: str, csrf: str=Form(...), expected_token: str=Form(...), template: str=Form(...)):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            kind_or_404(kind)
            check_csrf(request, csrf)
            try:
                await legal.save_draft(session, employee.id, kind, template, expected_token)
                await session.commit()
            except legal.LegalError as exc:
                await session.rollback()
                draft = await legal.draft_data(session, kind)
                draft.update(template=template[:legal.MAX_TEMPLATE], token=expected_token)
                return render(request, 'legal_editor.html', employee=employee, draft=draft,
                              title=legal.KINDS[kind], fields=legal.FIELDS,
                              versions=await legal.history(session, kind), error=str(exc), status_code=exc.status_code)
            return RedirectResponse(f'/documents/{kind}/preview', status_code=303)

    @app.get('/documents/{kind}/preview')
    async def preview_page(request: Request, kind: str):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            kind_or_404(kind)
            draft = await legal.draft_data(session, kind)
            return render(request, 'legal_preview.html', employee=employee, title=legal.KINDS[kind], draft=draft)

    @app.post('/documents/{kind}/publish')
    async def publish_page(request: Request, kind: str, csrf: str=Form(...), expected_token: str=Form(...), confirmed: str=Form('')):
        async with app.state.sessions() as session:
            employee = await admin(request, session)
            if employee is None:
                return login_redirect()
            kind_or_404(kind)
            check_csrf(request, csrf)
            try:
                version = await legal.publish(session, employee.id, kind, expected_token, confirmed)
                number = version.number
                await session.commit()
            except legal.LegalError as exc:
                await session.rollback()
                draft = await legal.draft_data(session, kind)
                return render(request, 'legal_preview.html', employee=employee, title=legal.KINDS[kind],
                              draft=draft, error=str(exc), status_code=exc.status_code)
            return RedirectResponse(f'/legal/{kind}/{number}', status_code=303)

    async def public_admin_link(request, session):
        # Public pages remain public; only a validated admin session gets the
        # convenience link. The /documents routes still enforce their own RBAC.
        if not request.session.get('staff_token'):
            return False
        employee = await current_employee(request, session)
        return employee is not None and employee.role == 'admin'

    @app.get('/legal')
    async def public_index(request: Request):
        async with app.state.sessions() as session:
            rows = [(kind, title, await legal.current_version(session, kind)) for kind,title in legal.KINDS.items()]
            return templates.TemplateResponse(request=request, name='legal_public.html', context={'rows':rows, 'version':None, 'title':'Документы сервиса',
                         'show_admin_link':await public_admin_link(request, session)})

    @app.get('/legal/{kind}')
    @app.get('/legal/{kind}/{number}')
    async def public_version(request: Request, kind: str, number: int | None = None):
        kind_or_404(kind)
        async with app.state.sessions() as session:
            version = await (legal.current_version(session, kind) if number is None else legal.version_by_number(session, kind, number))
            if version is None:
                raise HTTPException(404, 'Опубликованная редакция не найдена.')
            return templates.TemplateResponse(request=request, name='legal_public.html',
                context={'rows':None, 'version':version, 'title':legal.KINDS[kind],
                         'show_admin_link':await public_admin_link(request, session)})
