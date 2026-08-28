"""Маленький сервер раздачи готовых роликов.

Отдельный nginx не нужен: бот сам слушает порт и отдаёт файлы по ссылке
со случайным именем. Списка файлов наружу нет — угадать ссылку нельзя.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from app.config import config
from app.logs import get_logger
from app.publish import cleanup_old, public_dir

log = get_logger("сервер")

CLEANUP_EVERY = 6 * 3600


async def _health(_: web.Request) -> web.Response:
    return web.Response(text="бот жив\n")


async def _cleanup_loop() -> None:
    while True:
        try:
            cleanup_old()
        except Exception as exc:  # noqa: BLE001
            log.warning("Уборка старых роликов не удалась: %s", exc)
        await asyncio.sleep(CLEANUP_EVERY)


async def start_file_server() -> web.AppRunner:
    """Поднимает раздачу файлов и уборщик старых роликов."""
    app = web.Application()
    app.router.add_get("/", _health)
    app.router.add_static("/files/", path=str(public_dir()), show_index=False)

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=config.public_port)
    await site.start()

    asyncio.create_task(_cleanup_loop())
    log.info("Раздача файлов работает на порту %s", config.public_port)
    return runner
