"""Fail-closed restrictions for real Telegram delivery from a disposable local DB."""
from dataclasses import dataclass
import re

RECIPIENTS_ENV = 'PHOENIX_PREVIEW_RECIPIENTS'
AFTER_ENV = 'PHOENIX_PREVIEW_AFTER_REQUEST_ID'
MAX_ID = 2**63 - 1


def parse_recipients(raw):
    parts = raw.split(',')
    if not 1 <= len(parts) <= 20 or any(not re.fullmatch(r'[1-9][0-9]{0,18}', p.strip()) for p in parts):
        raise ValueError('Enter 1–20 positive numeric Telegram IDs separated by commas')
    values = frozenset(int(p.strip()) for p in parts)
    if max(values) > MAX_ID or len(values) != len(parts):
        raise ValueError('Invalid or duplicate Telegram ID')
    return values


@dataclass(frozen=True)
class PreviewDelivery:
    recipients: frozenset[int]
    after_request_id: int


def preview_policy(settings, env):
    scratch = re.fullmatch(r'phoenix_rehearsal_[0-9a-f]{32}', settings.postgres_db)
    configured = RECIPIENTS_ENV in env or AFTER_ENV in env
    if not scratch and not configured:
        return None
    if (not scratch or settings.app_env != 'development' or
            settings.postgres_host not in ('127.0.0.1', 'localhost', '::1') or settings.postgres_port != 5433):
        raise RuntimeError('Preview delivery requires a disposable local database')
    try:
        recipients = parse_recipients(env[RECIPIENTS_ENV])
        raw = env[AFTER_ENV]
        if not re.fullmatch(r'0|[1-9][0-9]{0,18}', raw) or int(raw) > MAX_ID:
            raise ValueError('Invalid request boundary')
    except (KeyError, ValueError) as exc:
        raise RuntimeError('Preview delivery requires an explicit recipient list and request boundary') from exc
    return PreviewDelivery(recipients, int(raw))
