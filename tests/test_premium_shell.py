import re

from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from app.web import frontend_assets


def test_login_uses_shell_and_preserves_form(web):
    client, _, _ = web
    page = client.get('/login')
    assert page.status_code == 200
    for marker in ('premium/shell.css', 'premium/shell.js', 'action="/login"', 'method="post"',
                   'name="login"', 'name="password" type="password"', 'autocomplete="current-password"',
                   'data-password-toggle', 'Рабочая панель'):
        assert marker in page.text
    assert csrf(page)
    assert 'staff-sidebar' not in page.text
    assert 'unsafe-inline' not in page.headers['content-security-policy']
    assert sign_in(client, 'wrong').status_code == 401
    assert sign_in(client).status_code == 303


def test_dispatcher_navigation_and_current_section(web):
    client, _, _ = web
    sign_in(client)
    page = client.get('/requests/42')
    assert page.status_code == 200
    for path in ('/requests', '/schedule', '/clients'):
        assert f'href="{path}" title=' in page.text
    for path in ('/catalog', '/employees', '/urgent-call', '/documents', '/bot-ui'):
        assert f'href="{path}" title=' not in page.text
    assert len(re.findall(r'aria-current="page"', page.text)) == 1
    assert re.search(r'href="/requests"[^>]+aria-current="page"', page.text)
    assert 'aria-controls="staff-sidebar"' in page.text
    assert 'action="/logout" method="post"' in page.text
    assert client.post('/logout', data={'csrf': csrf(page)}).status_code == 303
    assert client.get('/requests').status_code == 303


def test_admin_navigation_preserves_roles_and_links(web):
    client, actor, _ = web
    actor.role = 'admin'
    sign_in(client)
    page = client.get('/requests?archive=1')
    assert page.status_code == 200
    for path in ('/requests', '/schedule', '/clients', '/catalog', '/employees', '/urgent-call', '/documents', '/bot-ui'):
        assert f'href="{path}" title=' in page.text
    assert 'Phoenix Studio' in page.text
    assert 'Конструктор бота' in page.text
    assert 'href="/requests?archive=1"' in page.text
    assert len(re.findall(r'aria-current="page"', page.text)) == 1


def test_assets_and_security_headers(web):
    client, _, _ = web
    for path in ('shell.css', 'shell.js', 'components.css', 'components.js', 'tokens.css'):
        response = client.get('/static/premium/' + path)
        assert response.status_code == 200
        assert "style-src 'self'" in response.headers['content-security-policy']
        assert 'unsafe-inline' not in response.headers['content-security-policy']
    assert client.get('/requests').status_code == 303


def test_shell_escapes_employee_name(web):
    client, actor, _ = web
    actor.full_name = '<script>alert(123)</script>'
    sign_in(client)
    page = client.get('/requests')
    assert '&lt;script&gt;alert(123)&lt;/script&gt;' in page.text
    assert '<script>alert(123)</script>' not in page.text
