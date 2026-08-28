"""Озвучка голосами Microsoft Edge — бесплатно и без нагрузки на сервер.

Сервис отдаёт аудио вместе с границами слов, поэтому караоке получается точным
без всякого выравнивания: ни torch, ни моделей на диске не нужно.

Оговорка: это тот же механизм, которым читает вслух браузер Edge, и работает он
через недокументированный адрес. Обычно всё стабильно, но если Microsoft
что-то поменяет, озвучка может отвалиться — тогда переключаемся на другой
движок одной строкой в .env.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from app.config import config
from app.ff import probe_duration
from app.logs import get_logger
from app.tts.base import Speech, TtsError, TtsProvider, Word, split_words

log = get_logger("edge-tts")

# сервис считает время в стотысячных долях миллисекунды
TICKS_PER_SECOND = 10_000_000
RETRIES = 3
LETTERS = re.compile(r"[^\w']", re.UNICODE)


def _plain(word: str) -> str:
    return LETTERS.sub("", word.lower())


def merge_boundaries(text: str, boundaries: list[tuple[str, float, float]]) -> list[Word]:
    """Сводит границы слов от сервиса с исходным текстом.

    Сервис возвращает слова без запятых и точек, а нам они нужны: по знакам
    препинания субтитры разбиваются на строки. Поэтому берём время от сервиса,
    а написание — из нашего текста.
    """
    originals = split_words(text)

    if len(originals) == len(boundaries):
        return [
            Word(text=original, start=start, end=end)
            for original, (_, start, end) in zip(originals, boundaries)
        ]

    log.debug(
        "Слов в тексте %s, границ от сервиса %s — сопоставляю по буквам",
        len(originals), len(boundaries),
    )

    out: list[Word] = []
    cursor = 0
    for spoken, start, end in boundaries:
        target = _plain(spoken)
        found = None
        # сервис мог склеить или разбить слово — смотрим недалеко вперёд
        for offset in range(cursor, min(cursor + 3, len(originals))):
            candidate = _plain(originals[offset])
            if candidate == target or candidate.startswith(target):
                found = offset
                break
        if found is not None:
            out.append(Word(text=originals[found], start=start, end=end))
            cursor = found + 1
        else:
            out.append(Word(text=spoken, start=start, end=end))

    return out


class EdgeProvider(TtsProvider):
    name = "edge"

    def voice_key(self) -> str:
        return (
            f"edge|{config.edge_voice}|{config.edge_rate}"
            f"|{config.edge_pitch}|{config.edge_volume}"
        )

    def audio_suffix(self) -> str:
        return ".mp3"

    async def _once(self, text: str, out_path: Path) -> list[tuple[str, float, float]]:
        try:
            import edge_tts
        except ImportError as exc:
            raise TtsError(
                "Не установлен edge-tts.\nПоставь: pip install edge-tts"
            ) from exc

        speaker = edge_tts.Communicate(
            text,
            voice=config.edge_voice,
            rate=config.edge_rate,
            pitch=config.edge_pitch,
            volume=config.edge_volume,
        )

        audio = bytearray()
        boundaries: list[tuple[str, float, float]] = []

        async for chunk in speaker.stream():
            kind = chunk.get("type")
            if kind == "audio":
                audio.extend(chunk.get("data") or b"")
            elif kind == "WordBoundary":
                start = float(chunk.get("offset", 0)) / TICKS_PER_SECOND
                length = float(chunk.get("duration", 0)) / TICKS_PER_SECOND
                spoken = str(chunk.get("text") or "")
                if spoken.strip():
                    boundaries.append((spoken, start, start + length))

        if not audio:
            raise TtsError(
                "Сервис не прислал звук. Обычно помогает обновление:\n"
                "pip install --upgrade edge-tts\n"
                "Если не помогло — поставь в .env TTS_PROVIDER=kokoro или elevenlabs."
            )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(bytes(audio))
        return boundaries

    async def synth(self, text: str, out_path: Path) -> Speech:
        last_error: Exception | None = None

        for attempt in range(1, RETRIES + 1):
            try:
                boundaries = await self._once(text, out_path)
                break
            except TtsError:
                raise
            except Exception as exc:  # noqa: BLE001 — сеть может моргнуть
                last_error = exc
                if attempt < RETRIES:
                    pause = 2 * attempt
                    log.warning(
                        "Озвучка сорвалась (попытка %s из %s): %s. Жду %s с",
                        attempt, RETRIES, exc, pause,
                    )
                    await asyncio.sleep(pause)
        else:
            raise TtsError(
                f"Не смог получить озвучку после {RETRIES} попыток: {last_error}"
            )

        duration = await probe_duration(out_path)
        words = merge_boundaries(text, boundaries)

        if not words:
            from app.tts.base import distribute_words
            log.warning("Сервис не прислал границы слов — считаю тайминги приблизительно")
            words = distribute_words(text, duration)
        elif words[-1].end > duration:
            duration = words[-1].end

        log.debug("Озвучено %s знаков → %.1f с, слов %s", len(text), duration, len(words))
        return Speech(path=out_path, duration=duration, words=words)
