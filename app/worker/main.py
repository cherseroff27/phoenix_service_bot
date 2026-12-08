"""Independent notification sender; does not consume Telegram updates."""
import asyncio
import logging
import os
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter,
    TelegramUnauthorizedError, TelegramNotFound, TelegramNetworkError, TelegramServerError)
from sqlalchemy import text

from app.config import get_settings
from app.database.session import create_engine, create_session_factory
from app.services.notifications import DeliveryError, NotificationSettings, enqueue_reminders, process_one, recover_notifications

from app.worker.preview import preview_policy
from app.services.request_trash import purge_due
from app.services.bot_ui_runtime import RuntimeUI
from app.bot.ui_runtime import use_config

log = logging.getLogger(__name__)


async def send_message(bot, chat_id, message):
    try:
        await asyncio.wait_for(bot.send_message(chat_id, message, parse_mode=None), timeout=20)
    except TelegramRetryAfter as exc:
        raise DeliveryError('telegram_rate_limit', retry_after=exc.retry_after) from None
    except (TelegramForbiddenError, TelegramNotFound, TelegramBadRequest):
        raise DeliveryError('telegram_recipient_or_message_unavailable', permanent=True) from None
    except (TelegramNetworkError, TelegramServerError, TimeoutError):
        raise DeliveryError('telegram_temporary_error') from None
    # Unauthorized or unexpected exceptions stop this transaction, not the queue.


async def main():
    settings = get_settings()
    preview = preview_policy(settings, os.environ)
    config = NotificationSettings()
    token = settings.bot_token.get_secret_value().strip()
    if not token:
        raise RuntimeError('BOT_TOKEN missing')
    engine = create_engine()
    try:
        async with engine.connect() as c:
            if await c.scalar(text('SELECT current_database()')) != settings.postgres_db:
                raise RuntimeError('Unexpected database')
            if not await c.scalar(text("SELECT to_regclass('public.notifications') IS NOT NULL")):
                raise RuntimeError('Missing migrations')
        sessions = create_session_factory(engine)
        runtime = RuntimeUI(sessions)
        async with Bot(token=token) as bot:
            await bot.get_me()  # Check token before touching notification states.
            log.info('Notification worker started%s', ' (restricted preview)' if preview else '')
            next_reminder_scan = 0.0
            next_trash_scan = 0.0
            while True:
                try:
                    clock = asyncio.get_running_loop().time()
                    if clock >= next_trash_scan:
                        async with sessions.begin() as s:
                            removed = await purge_due(s, after_request_id=preview.after_request_id if preview else None)
                        if removed:
                            log.info('Expired test requests removed: %s', removed)
                        next_trash_scan = clock + 3600
                    if clock >= next_reminder_scan:
                        async with sessions.begin() as s:
                            now = datetime.now(timezone.utc)
                            restored = await recover_notifications(s, now)
                            count = await enqueue_reminders(s, config, now)
                        if restored:
                            log.info('Missing creation events queued: %s', restored)
                        if count:
                            log.info('Reminders queued: %s', count)
                        next_reminder_scan = clock + 60
                    for _ in range(50):
                        with use_config(await runtime.load()):
                            worked = await process_one(sessions, config, lambda chat, msg: send_message(bot, chat, msg), preview=preview)
                        if not worked:
                            break
                except TelegramUnauthorizedError:
                    raise
                except Exception as exc:
                    log.warning('Notification cycle failed: %s', type(exc).__name__)
                await asyncio.sleep(config.poll_seconds)
    finally:
        await engine.dispose()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info('Notification worker stopped')
    except Exception as exc:
        log.error('Worker stopped: %s', type(exc).__name__)
        raise SystemExit(1) from None
