"""Пускаем к боту только хозяина."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from app.config import config
from app.logs import get_logger

log = get_logger("доступ")


class AccessMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)

        if not config.allowed_user_ids:
            log.warning("Список разрешённых ID пуст. Пишет пользователь %s", user.id)
            if isinstance(event, Message):
                await event.answer(
                    "Бот пока никого не пускает.\n\n"
                    f"Твой ID: <code>{user.id}</code>\n\n"
                    "Впиши его в файл .env строкой\n"
                    f"<code>ALLOWED_USER_IDS={user.id}</code>\n"
                    "и перезапусти бота."
                )
            return None

        if user.id not in config.allowed_user_ids:
            log.warning("Чужой пользователь %s (@%s) — не пускаю", user.id, user.username)
            return None

        return await handler(event, data)
