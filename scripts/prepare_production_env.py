"""Create a new production environment without overwriting existing secrets.
Uses only the Python standard library. Fill in the real domain and bot token manually.
"""
from pathlib import Path
import argparse
import os
import re
import secrets

ROOT = Path(__file__).resolve().parents[1]
SECRET_KEYS = ('WEB_SECRET_KEY', 'PHOENIX_DB_ADMIN_PASSWORD', 'PHOENIX_OWNER_PASSWORD', 'PHOENIX_APP_PASSWORD')
DOMAIN = re.compile(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', re.ASCII)


def generate(path: Path) -> None:
    content = 'WEB_DOMAIN=admin.example.com\nBOT_TOKEN=replace_with_production_bot_token\n'
    content += ''.join(f'{key}={secrets.token_hex(32)}\n' for key in SECRET_KEYS)
    content += 'NOTIFY_URGENT_MINUTES=5\nNOTIFY_NORMAL_MINUTES=15\nNOTIFY_REPEAT_MINUTES=30\nNOTIFY_POLL_SECONDS=5\nNOTIFY_MAX_ATTEMPTS=8\n'
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as stream:
        stream.write(content)


def check(path: Path) -> None:
    values = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key) or key in values:
            raise ValueError('Use unique KEY=VALUE entries without quotes or spaces')
        values[key] = value
    domain = values.get('WEB_DOMAIN', '')
    if not DOMAIN.fullmatch(domain) or domain == 'example.com' or domain.endswith(('.example.com', '.invalid', '.test', '.localhost')):
        raise ValueError('Set a real WEB_DOMAIN without protocol or port')
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]{20,}', values.get('BOT_TOKEN', '')):
        raise ValueError('Set a real BOT_TOKEN')
    for key in SECRET_KEYS:
        if not re.fullmatch(r'[0-9a-f]{64}', values.get(key, '')):
            raise ValueError(f'Invalid secret: {key}')
    if len({values[k] for k in SECRET_KEYS}) != len(SECRET_KEYS):
        raise ValueError('Secrets must be independent')
    if os.name == 'posix' and path.stat().st_mode & 0o077:
        raise ValueError('Restrict .env.production permissions to 600')
    if any(key in os.environ and os.environ[key] != value for key, value in values.items()):
        raise ValueError('Conflicting environment variables override the file; unset them first')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['generate', 'check'])
    args = parser.parse_args()
    path = ROOT / '.env.production'
    try:
        if args.action == 'generate':
            generate(path)
            print('Created .env.production. Set WEB_DOMAIN and BOT_TOKEN; do not share the file.')
        else:
            check(path)
            print('Production configuration checks passed (syntax only).')
    except (OSError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
