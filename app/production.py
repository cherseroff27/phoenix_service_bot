"""Container-only entry point. Local development keeps its original commands."""
import argparse
import asyncio
import os
import re
import subprocess
import sys
import urllib.request

from sqlalchemy import text

from app.config import get_settings
from app.database.session import create_engine

PROXY_IP = '172.30.96.2'
DOMAIN = re.compile(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', re.ASCII)


def valid_domain(domain: str) -> bool:
    return bool(DOMAIN.fullmatch(domain)) and not domain.endswith(('.example.com', '.invalid', '.test', '.localhost')) and domain != 'example.com'


def validate_production(settings, domain: str, mode: str) -> None:
    if settings.app_env != 'production' or settings.postgres_host != 'postgres' or settings.postgres_port != 5432:
        raise ValueError('Production settings required')
    if settings.postgres_db != 'phoenix_service_db':
        raise ValueError('Unexpected production database')
    expected_role = 'phoenix_owner' if mode == 'initdb' else 'phoenix_app'
    if settings.postgres_user != expected_role:
        raise ValueError('Unexpected production database role')
    if not valid_domain(domain):
        raise ValueError('Set a real WEB_DOMAIN without scheme or port')
    for value in (settings.postgres_password.get_secret_value(), settings.web_secret_key.get_secret_value()):
        if not re.fullmatch(r'[0-9a-f]{64}', value):
            raise ValueError('Generate independent 64-character hex secrets')
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]{20,}', settings.bot_token.get_secret_value()):
        raise ValueError('Set a real production BOT_TOKEN')


async def restrict_migration_table():
    engine = create_engine()
    try:
        async with engine.begin() as conn:
            await conn.execute(text('REVOKE INSERT, UPDATE, DELETE ON TABLE alembic_version FROM phoenix_app'))
    finally:
        await engine.dispose()


def web_app(secret: str, domain: str):
    from fastapi.responses import JSONResponse
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from app.web.main import create_app

    app = create_app(secret, secure_cookie=True)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[domain])

    @app.get('/healthz', include_in_schema=False)
    async def healthz():
        try:
            async with asyncio.timeout(4):
                async with app.state.sessions() as session:
                    await session.execute(text('SELECT 1'))
            return {'status': 'ok'}
        except Exception:
            return JSONResponse({'status': 'unavailable'}, status_code=503)

    return app


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['initdb', 'bot', 'worker', 'web', 'health'])
    mode = parser.parse_args().mode
    domain = os.environ.get('WEB_DOMAIN', '')
    settings = get_settings()
    validate_production(settings, domain, mode)
    if mode == 'initdb':
        subprocess.run([sys.executable, '-m', 'alembic', 'upgrade', 'head'], check=True)
        subprocess.run([sys.executable, '-m', 'alembic', 'check'], check=True)
        subprocess.run([sys.executable, '-m', 'scripts.seed_data', '--db', 'main'], check=True)
        asyncio.run(restrict_migration_table())
    elif mode == 'web':
        import uvicorn
        uvicorn.run(web_app(settings.web_secret_key.get_secret_value(), domain),
                    host='0.0.0.0', port=8000, workers=1, access_log=False,
                    proxy_headers=True, forwarded_allow_ips=PROXY_IP)
    elif mode == 'health':
        request = urllib.request.Request('http://127.0.0.1:8000/healthz', headers={'Host': domain})
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status != 200:
                return 1
    else:
        os.execv(sys.executable, [sys.executable, '-u', '-m', f'app.{mode}.main'])
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Never echo credential-containing settings or exception arguments.
        print(f'Production startup failed: {type(exc).__name__}', file=sys.stderr)
        raise SystemExit(1) from None
