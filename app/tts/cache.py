"""Кэш озвучки.

Ключ — хэш от (текст + провайдер + голос + настройки). Поэтому вставка абзаца
в начало сценария не сбрасывает кэш, а смена голоса — сбрасывает.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.config import config
from app.logs import get_logger
from app.storage import read_json, text_sha256, write_json_atomic
from app.tts.base import Speech, Word

log = get_logger("кэш-озвучки")


def cache_dir() -> Path:
    path = config.data_dir / "cache" / "tts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def make_key(text: str, provider: str, voice_key: str) -> str:
    return text_sha256(text.strip(), provider, voice_key)


@dataclass
class CacheEntry:
    key: str
    audio: Path
    duration: float
    words: list[Word]


def lookup(key: str) -> Optional[CacheEntry]:
    meta_path = cache_dir() / f"{key}.json"
    meta = read_json(meta_path)
    if not meta:
        return None
    audio = cache_dir() / meta.get("audio", "")
    if not audio.exists():
        log.warning("В кэше есть запись %s, но файла нет — переозвучу", key[:8])
        return None
    return CacheEntry(
        key=key,
        audio=audio,
        duration=float(meta.get("duration", 0.0)),
        words=[Word.from_list(row) for row in meta.get("words", [])],
    )


def store(key: str, speech: Speech) -> CacheEntry:
    target = cache_dir() / f"{key}{speech.path.suffix}"
    if speech.path.resolve() != target.resolve():
        shutil.copy2(speech.path, target)
    write_json_atomic(
        cache_dir() / f"{key}.json",
        {
            "audio": target.name,
            "duration": round(speech.duration, 3),
            "words": [word.to_list() for word in speech.words],
        },
    )
    log.debug("В кэш положена озвучка %s (%.1f с)", key[:8], speech.duration)
    return CacheEntry(key=key, audio=target, duration=speech.duration, words=speech.words)


def clear() -> int:
    """Чистит весь кэш, возвращает сколько файлов удалено."""
    count = 0
    for item in cache_dir().iterdir():
        if item.is_file():
            item.unlink()
            count += 1
    log.info("Кэш озвучки очищен, удалено файлов: %s", count)
    return count


def size_bytes() -> int:
    return sum(item.stat().st_size for item in cache_dir().iterdir() if item.is_file())
