#!/usr/bin/env python3
"""Точка входа: запуск телеграм-бота.

Запуск:  python3 bot.py
"""

from __future__ import annotations

import asyncio
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from app.access import AccessMiddleware
from app.config import config
from app.ff import ffmpeg_available, ffprobe_available
from app.handlers import build_router
from app.logs import get_logger, setup_logging

log = get_logger("старт")

COMMANDS = [
    BotCommand(command="new", description="новый проект"),
    BotCommand(command="projects", description="список проектов"),
    BotCommand(command="open", description="открыть проект"),
    BotCommand(command="images", description="контрольный лист картинок"),
    BotCommand(command="status", description="что сейчас в проекте"),
    BotCommand(command="help", description="список команд"),
]


def preflight() -> bool:
    """Проверяем окружение и понятно рассказываем, чего не хватает."""
    ok = True

    if not config.bot_token:
        log.error("Нет токена бота. Создай файл .env и впиши BOT_TOKEN=... (взять у @BotFather)")
        ok = False

    if not config.allowed_user_ids:
        log.warning(
            "В .env не заполнен ALLOWED_USER_IDS. Бот запустится, но никого не пустит — "
            "напиши ему любое сообщение, он подскажет твой ID."
        )

    if not ffmpeg_available():
        log.warning(
            "ffmpeg не найден. Приём картинок работает, но растянуть узкую картинку я не смогу. "
            "Поставь: sudo apt install ffmpeg"
        )
    if not ffprobe_available():
        log.warning("ffprobe не найден (он идёт в комплекте с ffmpeg).")

    config.data_dir.mkdir(parents=True, exist_ok=True)
    config.projects_dir.mkdir(parents=True, exist_ok=True)
    log.info("Папка с данными: %s", config.data_dir)
    return ok


async def main() -> None:
    setup_logging()
    if not preflight():
        sys.exit(1)

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = Dispatcher()
    dispatcher.message.middleware(AccessMiddleware())
    dispatcher.include_router(build_router())

    me = await bot.get_me()
    log.info("Бот запущен: @%s", me.username)

    try:
        await bot.set_my_commands(COMMANDS)
    except Exception as exc:  # noqa: BLE001
        log.warning("Не смог обновить меню команд: %s", exc)

    # старые сообщения после простоя не разбираем, чтобы не принять картинки дважды
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()
        log.info("Бот остановлен")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Остановлено с клавиатуры")
