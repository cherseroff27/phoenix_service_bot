from app.web.help_content import help_topics, help_topic_for_path
from test_dispatch_web import web, sign_in  # noqa: F401


def test_help_requires_login(web):
    client, _, _ = web
    r = client.get('/help')
    assert r.status_code == 303 and r.headers['location'] == '/login'


def test_dispatcher_help_is_role_filtered(web):
    client, _, _ = web
    sign_in(client)
    r = client.get('/help?topic=trash')
    assert r.status_code == 200
    assert 'guide-requests' in r.text and 'guide-schedule' in r.text
    assert 'guide-trash' not in r.text and 'guide-studio' not in r.text
    assert 'guide-documents' not in r.text


def test_admin_help_and_selected_topic(web):
    client, actor, _ = web
    actor.role = 'admin'
    sign_in(client)
    r = client.get('/help?topic=trash')
    assert r.status_code == 200 and 'id="guide-trash"' in r.text
    assert 'id="guide-studio"' in r.text and 'id="guide-documents"' in r.text
    assert 'data-guide open' in r.text
    assert 'unsafe-inline' not in r.headers['content-security-policy']


def test_search_and_escaping(web):
    client, _, _ = web
    sign_in(client)
    r = client.get('/help', params={'q': 'интервалы'})
    assert 'guide-schedule' in r.text and 'guide-clients' not in r.text
    r = client.get('/help', params={'q': '<script>alert(1)</script>'})
    assert 'Ничего не найдено' in r.text and '<script>alert(1)</script>' not in r.text


def test_context_links(web):
    client, _, _ = web
    sign_in(client)
    r = client.get('/requests/42')
    assert 'href="/help?topic=requests#guide-requests"' in r.text
    assert 'rel="noopener"' in r.text
    assert help_topic_for_path('/requests/42/assignments') == 'schedule'
    assert help_topic_for_path('/bot-ui/media') == 'media'
    assert help_topic_for_path('/requests/trash') == 'trash'
    assert help_topic_for_path('/requests-other') == ''


def test_help_topic_integrity():
    admin = help_topics('admin')
    dispatcher = help_topics('dispatcher')
    assert len(admin) == 14 and len(dispatcher) == 4
    assert len({x['key'] for x in admin}) == len(admin)
    assert all(t['url'].startswith('/') and len(t['steps']) >= 3 for t in admin)
    assert help_topics('dispatcher', 'корзина') == []
