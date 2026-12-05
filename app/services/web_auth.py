"""Server-side staff sessions and bounded single-process login throttling."""
import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app.database.models import StaffSession

SESSION_SECONDS = 8 * 3600


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def valid_token(token) -> bool:
    return isinstance(token, str) and len(token) == 43 and all(
        c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_' for c in token
    )


async def create_session(session, employee_id: int, fingerprint: str) -> str:
    now = datetime.now(timezone.utc)
    token = secrets.token_urlsafe(32)
    # Expired sessions are never accepted, and are removed on successful logins.
    await session.execute(delete(StaffSession).where(StaffSession.expires_at <= now))
    session.add(StaffSession(token_hash=token_hash(token), employee_id=employee_id,
                             fingerprint=fingerprint, expires_at=now + timedelta(seconds=SESSION_SECONDS)))
    await session.flush()
    return token


async def find_session(session, token):
    if not valid_token(token):
        return None
    return await session.scalar(select(StaffSession).where(
        StaffSession.token_hash == token_hash(token),
        StaffSession.expires_at > datetime.now(timezone.utc)))


async def revoke_session(session, token):
    if valid_token(token):
        await session.execute(delete(StaffSession).where(StaffSession.token_hash == token_hash(token)))


class LoginLimiter:
    """Fixed 15-minute windows; counts attempts before hashing, not only failures.

    This is deliberately process-local: production must run one web process and
    configure trusted reverse-proxy client addresses. Restart resets counters.
    Successful login clears the account/IP counter, not the IP-wide counter.
    """
    def __init__(self, *, window=900, per_account_ip=5, per_ip=30, max_keys=10000, clock=time.monotonic):
        self.window = window
        self.per_account_ip = per_account_ip
        self.per_ip = per_ip
        self.max_keys = max_keys
        self.clock = clock
        self.entries = {}
        self.next_cleanup = 0

    def _keys(self, ip, login):
        return ('ip', ip), ('account', ip, token_hash(login[:100]))

    def reserve(self, ip, login):
        now = self.clock()
        if now >= self.next_cleanup:
            self.entries = {k: v for k, v in self.entries.items() if v[0] > now}
            self.next_cleanup = now + min(60, self.window)
        keys = self._keys(ip, login)
        limits = (self.per_ip, self.per_account_ip)
        waits = []
        for key, limit in zip(keys, limits):
            end, count = self.entries.get(key, (0, 0))
            if end <= now:
                self.entries.pop(key, None)
            elif count >= limit:
                waits.append(max(1, int(end - now + 0.999)))
        if waits:
            return max(waits)
        if len(self.entries) + sum(k not in self.entries for k in keys) > self.max_keys:
            return self.window
        for key in keys:
            end, count = self.entries.get(key, (now + self.window, 0))
            self.entries[key] = (end, count + 1)
        return 0

    def success(self, ip, login):
        self.entries.pop(self._keys(ip, login)[1], None)
