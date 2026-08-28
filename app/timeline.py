"""Раскладка по времени: кто когда показывается и звучит."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from app.config import config
from app.projects import Project
from app.tts.base import Word


@dataclass
class Slot:
    """Один кусок: картинка, её текст и место на общей дорожке."""

    index: int
    image: int
    text: str
    speech: float      # длина озвучки, секунды
    pause: float       # тишина после куска
    start: float       # начало на общей дорожке
    audio: str         # путь к файлу озвучки внутри проекта
    words: list[Word]

    @property
    def display(self) -> float:
        """Сколько картинка висит на экране: озвучка плюс пауза после неё."""
        return self.speech + self.pause

    @property
    def end(self) -> float:
        return self.start + self.display

    @property
    def too_short(self) -> bool:
        return self.display < config.warn_short_seconds

    @property
    def too_long(self) -> bool:
        return self.display > config.warn_long_seconds


def build_timeline(project: Project) -> list[Slot]:
    """Собирает раскладку из манифеста. Требует, чтобы озвучка уже была."""
    segments = project.data.get("segments") or []
    slots: list[Slot] = []
    cursor = 0.0
    last = len(segments) - 1

    for index, record in enumerate(segments):
        speech = float(record.get("duration") or 0.0)
        pause = config.segment_pause if index < last else 0.0
        slots.append(
            Slot(
                index=index,
                image=int(record.get("image", 0)),
                text=record.get("text") or "",
                speech=speech,
                pause=pause,
                start=cursor,
                audio=record.get("audio") or "",
                words=[Word.from_list(row) for row in (record.get("words") or [])],
            )
        )
        cursor += speech + pause

    return slots


def total_seconds(slots: Sequence[Slot]) -> float:
    return sum(slot.display for slot in slots)


def unique_images(slots: Sequence[Slot]) -> list[int]:
    seen: list[int] = []
    for slot in slots:
        if slot.image not in seen:
            seen.append(slot.image)
    return sorted(seen)
