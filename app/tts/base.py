"""Общий интерфейс озвучки. Провайдеры подключаются через него."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence


@dataclass
class Word:
    """Слово и когда оно звучит (секунды от начала куска)."""

    text: str
    start: float
    end: float

    def to_list(self) -> list[Any]:
        return [self.text, round(self.start, 3), round(self.end, 3)]

    @staticmethod
    def from_list(row: Sequence[Any]) -> "Word":
        return Word(text=str(row[0]), start=float(row[1]), end=float(row[2]))


@dataclass
class Speech:
    """Результат озвучки одного куска текста."""

    path: Path
    duration: float
    words: list[Word]


class TtsError(RuntimeError):
    """Озвучка не получилась. В тексте — причина по-русски."""


class TtsProvider(ABC):
    """Один общий интерфейс: текст на входе, аудио и слова с таймингами на выходе."""

    name: str = "неизвестно"

    @abstractmethod
    def voice_key(self) -> str:
        """Строка, описывающая голос и настройки. Входит в ключ кэша."""

    @abstractmethod
    def audio_suffix(self) -> str:
        """Расширение файла, который отдаёт провайдер: .wav или .mp3."""

    @abstractmethod
    async def synth(self, text: str, out_path: Path) -> Speech:
        """Озвучивает текст в файл out_path."""

    async def warmup(self) -> None:
        """Заранее поднять модели, чтобы первый кусок не ждал долго."""
        return None


WORD_RE = re.compile(r"\S+")


def split_words(text: str) -> list[str]:
    return WORD_RE.findall(text.replace("\n", " "))


def distribute_words(text: str, duration: float, start: float = 0.0) -> list[Word]:
    """Запасной вариант: раскидать слова по времени пропорционально длине.

    Используется, если выравнивание не сработало. Для караоке это заметно хуже,
    поэтому в логах всегда пишем, что сработала подстраховка.
    """
    words = split_words(text)
    if not words:
        return []
    weights = [len(word) + 1 for word in words]
    total = sum(weights)
    out: list[Word] = []
    cursor = start
    for word, weight in zip(words, weights):
        span = duration * weight / total
        out.append(Word(text=word, start=cursor, end=cursor + span))
        cursor += span
    return out
