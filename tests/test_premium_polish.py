from test_dispatch_web import web, sign_in  # noqa: F401


def test_polish_is_loaded_after_page_styles(web):
    client, _, _ = web
    sign_in(client)
    page = client.get('/requests')
    assert page.status_code == 200
    assert page.text.index('premium/dispatch.css') < page.text.index('premium/polish.css')
    assert page.text.index('premium/components.js') < page.text.index('premium/dispatch.js')
    assert "style-src 'self'" in page.headers['content-security-policy']
    assert 'unsafe-inline' not in page.headers['content-security-policy']
    assert page.headers['cache-control'] == 'no-store'


def test_drawer_has_explicit_busy_and_refresh_controls(web):
    client, _, _ = web
    sign_in(client)
    page = client.get('/requests?view=kanban&q=test')
    assert 'id="pd-drawer-content" aria-busy="false"' in page.text
    assert 'data-drawer-reload href="' in page.text
    from html import unescape
    import re
    url = unescape(re.search(r'data-drawer-reload href="([^"]+)"', page.text).group(1))
    assert url.startswith('/requests?') and 'view=kanban' in url and 'q=test' in url


def test_shared_assets_have_same_origin_and_no_cache(web):
    client, _, _ = web
    for name in ('polish.css', 'components.js', 'shell.js', 'dispatch.js', 'schedule.js', 'material-gallery.js'):
        response = client.get('/static/premium/' + name)
        assert response.status_code == 200
        assert response.headers['cache-control'] == 'no-store'
        assert 'unsafe-inline' not in response.headers['content-security-policy']
