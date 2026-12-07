"""Read only the latest published version, never the draft.

Per-process cache keyed by immutable version ID; check the ID on each interaction.
No database transaction is retained during Telegram network operations.
"""
import asyncio
import logging
import time
from app.services import bot_ui_versions as versions

log = logging.getLogger(__name__)


class RuntimeUI:
    def __init__(self, sessions):
        self.sessions = sessions
        self._id = None
        self._config = None
        self._lock = asyncio.Lock()
        self._last_warning = -60.0

    async def _load(self):
        async with self._lock:
            async with self.sessions() as session:
                current = await versions.selected_id(session)
                if current != self._id:
                    if current:
                        version, config = await versions.selected_config(session)
                        self._id, self._config = version, config
                    else:
                        self._id, self._config = 0, None
                return self._config

    async def load(self):
        try:
            return await asyncio.wait_for(self._load(), timeout=2)
        except Exception as exc:
            # Failure affects presentation only. Never leak contents or credentials.
            now = time.monotonic()
            if now - self._last_warning >= 60:
                log.warning('Published UI unavailable; standard presentation: %s', type(exc).__name__)
                self._last_warning = now
            return None


async def dispatch_with_ui(runtime, preview, handler, event, data):
    """Middleware body kept transport-independent for testing isolation."""
    from app.bot.ui_runtime import use_config
    if preview is not None:
        incoming = event.message or event.callback_query
        if incoming is None or incoming.from_user is None or incoming.from_user.id not in preview.recipients:
            return None
    with use_config(await runtime.load()):
        return await handler(event, data)
