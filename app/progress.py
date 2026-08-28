"""Прогресс долгих операций: одно сообщение, которое обновляется."""

from __future__ import annotations

import time

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import Message

from app.logs import get_logger

log = get_logger("прогресс")


def human_time(seconds: float) -> str:
    """Секунды → 8:42 или 1:05:03."""
    seconds = max(0, int(round(seconds)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def human_minutes(seconds: float) -> str:
    """Секунды → «примерно 12 минут», по-человечески."""
    minutes = seconds / 60
    if minutes < 1:
        return f"{int(round(seconds))} секунд"
    if minutes < 60:
        return f"{int(round(minutes))} мин"
    hours = minutes / 60
    return f"{hours:.1f} ч"


class Progress:
    """Держит одно сообщение и переписывает его, не спамя чат."""

    def __init__(self, message: Message, title: str, min_interval: float = 3.0) -> None:
        self._source = message
        self._title = title
        self._interval = min_interval
        self._holder: Message | None = None
        self._last_sent = 0.0
        self._last_text = ""
        self.started = time.monotonic()

    async def start(self, text: str = "") -> None:
        body = f"{self._title}\n{text}".strip()
        self._holder = await self._source.answer(body)
        self._last_text = body
        self._last_sent = time.monotonic()

    async def _write(self, body: str, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self._last_sent < self._interval:
            return
        if body == self._last_text:
            return
        if self._holder is None:
            await self.start(body)
            return
        try:
            await self._holder.edit_text(body)
            self._last_text = body
            self._last_sent = now
        except TelegramRetryAfter as exc:
            log.warning("Телеграм просит подождать %s с", exc.retry_after)
            self._last_sent = now + exc.retry_after
        except TelegramBadRequest as exc:
            if "not modified" not in str(exc):
                log.warning("Не смог обновить прогресс: %s", exc)
            self._last_sent = now

    async def update(self, done: int, total: int, note: str = "") -> None:
        elapsed = time.monotonic() - self.started
        line = f"{note}: {done} из {total}" if note else f"{done} из {total}"
        if done >= 2 and elapsed > 5:
            left = elapsed / done * (total - done)
            line += f"\nосталось примерно {human_minutes(left)}"
        await self._write(f"{self._title}\n{line}", force=False)

    async def finish(self, text: str) -> None:
        await self._write(f"{self._title}\n{text}", force=True)

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started
