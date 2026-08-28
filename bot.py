#!/usr/bin/env python3
"""Точка входа: запуск телеграм-бота.

Запуск:  python3 bot.py
"""

from __future__ import annotations

import asyncio
import sys
import time

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from app.access import AccessMiddleware
from app.config import config
from app.ff import ffmpeg_available, ffprobe_available
from app.handlers import build_router
from app.tts import KNOWN as KNOWN_TTS
from app.logs import get_logger, setup_logging
from app.publish import cleanup_old, guess_base_url
from app.webserver import start_file_server

log = get_logger("старт")

async def remind_about_server(bot: Bot) -> None:
    """Напоминает удалить сервер, если он арендован по часам.

    Забыть про поднятый сервер — единственный способ потратить на нём лишнее.
    """
    if config.remind_hours <= 0 or not config.allowed_user_ids:
        return

    started = time.monotonic()
    owner = config.allowed_user_ids[0]

    while True:
        await asyncio.sleep(config.remind_hours * 3600)
        hours = (time.monotonic() - started) / 3600

        lines = [f"Сервер работает уже {hours:.0f} ч."]
        if config.hourly_cost > 0:
            lines.append(f"Потрачено примерно {hours * config.hourly_cost:.2f} €.")
        lines.append("")
        lines.append(
            "Если на сегодня всё — скачай готовые ролики по ссылкам "
            "и удали сервер в панели хостинга. Ссылки живут только пока жив сервер."
        )

        try:
            await bot.send_message(owner, "\n".join(lines))
            log.info("Отправлено напоминание про сервер (работает %.1f ч)", hours)
        except Exception as exc:  # noqa: BLE001
            log.warning("Не смог отправить напоминание: %s", exc)


COMMANDS = [
    BotCommand(command="new", description="новый проект"),
    BotCommand(command="projects", description="список проектов"),
    BotCommand(command="open", description="открыть проект"),
    BotCommand(command="images", description="контрольный лист картинок"),
    BotCommand(command="text", description="прислать сценарий"),
    BotCommand(command="plan", description="сухой прогон: тайминги без рендера"),
    BotCommand(command="render", description="собрать видео"),
    BotCommand(command="replace", description="заменить картинку"),
    BotCommand(command="subs", description="субтитры вкл/выкл"),
    BotCommand(command="zoom", description="как часто зум по картинкам"),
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

    if config.tts_provider not in KNOWN_TTS:
        log.error(
            "В .env непонятный TTS_PROVIDER=%s. Должно быть одно из: %s",
            config.tts_provider, ", ".join(KNOWN_TTS),
        )
        ok = False

    config.data_dir.mkdir(parents=True, exist_ok=True)
    config.projects_dir.mkdir(parents=True, exist_ok=True)
    config.public_dir.mkdir(parents=True, exist_ok=True)
    log.info("Папка с данными: %s", config.data_dir)
    log.info("Движок озвучки: %s", config.tts_provider)
    if not config.public_base_url:
        log.warning(
            "В .env не заполнен PUBLIC_BASE_URL. Ссылки соберу по адресу %s — "
            "если он неверный, впиши свой.", guess_base_url(),
        )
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

    try:
        runner = await start_file_server()
    except OSError as exc:
        log.error(
            "Не смог занять порт %s для раздачи файлов: %s. "
            "Поменяй PUBLIC_PORT в .env или освободи порт.", config.public_port, exc,
        )
        sys.exit(1)

    cleanup_old()

    me = await bot.get_me()
    log.info("Бот запущен: @%s", me.username)

    try:
        await bot.set_my_commands(COMMANDS)
    except Exception as exc:  # noqa: BLE001
        log.warning("Не смог обновить меню команд: %s", exc)

    if config.remind_hours > 0:
        asyncio.create_task(remind_about_server(bot))
        log.info("Буду напоминать про сервер каждые %s ч", config.remind_hours)

    # старые сообщения после простоя не разбираем, чтобы не принять картинки дважды
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()
        await runner.cleanup()
        log.info("Бот остановлен")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Остановлено с клавиатуры")
