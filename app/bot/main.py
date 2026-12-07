import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BotCommand
from sqlalchemy import text

from app.bot.handlers.client import router
from app.bot.handlers.catalog import router as catalog_router
from app.bot.handlers.requests import router as requests_router
from app.config import get_settings
from app.database.session import create_engine, create_session_factory
from app.services.bot_ui_runtime import RuntimeUI, dispatch_with_ui
from app.worker.preview import preview_policy

logger = logging.getLogger(__name__)


async def main() -> None:
    settings = get_settings()
    preview = preview_policy(settings, os.environ)
    token = settings.bot_token.get_secret_value().strip()
    if not token:
        raise RuntimeError('BOT_TOKEN is missing. Set a dedicated test bot token in .env.')
    engine = create_engine()
    try:
        async with engine.connect() as connection:
            database = await connection.scalar(text('SELECT current_database()'))
            if database != settings.postgres_db:
                raise RuntimeError('Unexpected database')
            if not await connection.scalar(text("SELECT to_regclass('public.users') IS NOT NULL")):
                raise RuntimeError('Database migrations are missing')
        logger.info('Database connection verified: %s', database)
        sessions = create_session_factory(engine)
        runtime = RuntimeUI(sessions)
        dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
        @dp.update.outer_middleware()
        async def published_ui(handler, event, data):
            return await dispatch_with_ui(runtime, preview, handler, event, data)

        dp.include_router(router)
        dp.include_router(catalog_router)
        dp.include_router(requests_router)
        async with Bot(token=token) as bot:
            # A dedicated polling bot must not be simultaneously used for webhooks.
            info = await bot.get_webhook_info()
            if info.url:
                raise RuntimeError('Webhook is configured; use a dedicated polling test bot')
            await bot.set_my_commands([BotCommand(command='start', description='Главное меню'),
                                       BotCommand(command='legal', description='Документы сервиса'),
                                       BotCommand(command='cancel', description='Отменить действие')])
            logger.info('Phoenix bot started (polling)')
            await dp.start_polling(bot, session_factory=sessions,
                                   allowed_updates=dp.resolve_used_update_types(), close_bot_session=False)
    finally:
        await engine.dispose()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info('Bot stopped')
    except Exception as exc:
        # Do not print token, connection credentials, or personal data in tracebacks.
        logger.error('Bot stopped with error: %s', type(exc).__name__)
        raise SystemExit(1) from None
