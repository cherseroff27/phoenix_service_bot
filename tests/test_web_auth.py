from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, text

from app.config import get_settings
from app.database.models import Employee, StaffSession
from app.database.session import create_engine, create_session_factory
from app.services import web_auth
from test_dispatch_web import csrf, sign_in, web  # noqa: F401


def test_logout_rejects_replayed_cookie(web):
    client, _, _ = web
    assert sign_in(client).status_code == 303
    saved = client.cookies.get('phoenix_staff')
    assert client.post('/logout', data={'csrf': csrf(client.get('/requests'))}).status_code == 303
    client.cookies.clear()
    client.cookies.set('phoenix_staff', saved)
    assert client.get('/requests').status_code == 303


def test_login_rotates_previous_session(web):
    client, _, _ = web
    assert sign_in(client).status_code == 303
    page = client.get('/requests')
    old = client.cookies.get('phoenix_staff')
    assert client.post('/login', data={'login': 'admin', 'password': 'test-password-123', 'csrf': csrf(page)}).status_code == 303
    new = client.cookies.get('phoenix_staff')
    assert old != new
    client.cookies.clear()
    client.cookies.set('phoenix_staff', old)
    assert client.get('/requests').status_code == 303
    client.cookies.clear()
    client.cookies.set('phoenix_staff', new)
    assert client.get('/requests').status_code == 200


def test_login_throttle_http(web):
    client, _, _ = web
    for _ in range(5):
        assert sign_in(client, 'wrong').status_code == 401
    response = sign_in(client)
    assert response.status_code == 429
    assert int(response.headers['Retry-After']) > 0
    assert client.get('/requests').status_code == 303


def test_limiter_expiry_and_ip_budget():
    t = [0]
    limiter = web_auth.LoginLimiter(window=60, per_account_ip=2, per_ip=3, clock=lambda: t[0])
    assert limiter.reserve('ip1', 'admin') == 0
    assert limiter.reserve('ip1', 'admin') == 0
    assert limiter.reserve('ip1', 'admin') == 60
    assert limiter.reserve('ip1', 'other') == 0
    assert limiter.reserve('ip1', 'another') == 60
    assert limiter.reserve('ip2', 'admin') == 0
    t[0] = 60
    assert limiter.reserve('ip1', 'admin') == 0
    limiter.success('ip1', 'admin')
    assert limiter.reserve('ip1', 'admin') == 0
    assert limiter.reserve('ip1', 'admin') == 0
    assert limiter.reserve('ip1', 'admin') == 60


def test_limiter_bounded():
    limiter = web_auth.LoginLimiter(max_keys=2)
    assert limiter.reserve('ip1', 'a') == 0
    assert limiter.reserve('ip2', 'b') > 0
    assert len(limiter.entries) == 2


async def test_web_auth_database():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db
            assert actual.endswith('_test_db')
            try:
                emp = Employee(full_name='Тест', role='dispatcher', login=uuid4().hex, password_hash='test-only')
                session.add(emp)
                await session.flush()
                first = await web_auth.create_session(session, emp.id, 'a'*64)
                second = await web_auth.create_session(session, emp.id, 'a'*64)
                assert first != second
                record = await web_auth.find_session(session, first)
                assert record.employee_id == emp.id
                assert record.token_hash == web_auth.token_hash(first) != first
                await web_auth.revoke_session(session, first)
                assert await web_auth.find_session(session, first) is None
                record = await web_auth.find_session(session, second)
                record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                await session.flush()
                assert await web_auth.find_session(session, second) is None
                assert await web_auth.find_session(session, 'bad') is None
                await web_auth.create_session(session, emp.id, 'a'*64)
                assert await session.scalar(select(StaffSession).where(StaffSession.token_hash == web_auth.token_hash(second))) is None
            finally:
                await session.rollback()
    finally:
        await engine.dispose()
