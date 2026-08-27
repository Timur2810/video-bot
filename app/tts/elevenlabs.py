"""Озвучка ElevenLabs — по API, тайминги приходят вместе со звуком."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import aiohttp

from app.config import config
from app.logs import get_logger
from app.tts.base import Speech, TtsError, TtsProvider, Word, distribute_words

log = get_logger("elevenlabs")

API_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps"
TIMEOUT = aiohttp.ClientTimeout(total=180)


def words_from_alignment(alignment: dict[str, Any], text: str, duration: float) -> list[Word]:
    """Посимвольные тайминги → слова."""
    characters = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    if not characters or len(characters) != len(starts) or len(characters) != len(ends):
        log.warning("ElevenLabs прислал тайминги в неожиданном виде — считаю приблизительно")
        return distribute_words(text, duration)

    words: list[Word] = []
    buffer = ""
    start = 0.0
    end = 0.0
    for char, char_start, char_end in zip(characters, starts, ends):
        if char.strip():
            if not buffer:
                start = float(char_start)
            buffer += char
            end = float(char_end)
        elif buffer:
            words.append(Word(text=buffer, start=start, end=end))
            buffer = ""
    if buffer:
        words.append(Word(text=buffer, start=start, end=end))
    return words


class ElevenLabsProvider(TtsProvider):
    name = "elevenlabs"

    def voice_key(self) -> str:
        return (
            f"elevenlabs|{config.eleven_voice_id}|{config.eleven_model}"
            f"|{config.eleven_stability}|{config.eleven_similarity}"
        )

    def audio_suffix(self) -> str:
        return ".mp3"

    async def synth(self, text: str, out_path: Path) -> Speech:
        if not config.eleven_api_key:
            raise TtsError("Нет ключа ElevenLabs. Впиши ELEVENLABS_API_KEY в .env")
        if not config.eleven_voice_id:
            raise TtsError("Не выбран голос ElevenLabs. Впиши ELEVENLABS_VOICE_ID в .env")

        payload = {
            "text": text,
            "model_id": config.eleven_model,
            "voice_settings": {
                "stability": config.eleven_stability,
                "similarity_boost": config.eleven_similarity,
            },
        }
        url = API_URL.format(voice_id=config.eleven_voice_id)

        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
                async with session.post(
                    url,
                    json=payload,
                    headers={"xi-api-key": config.eleven_api_key},
                ) as response:
                    body = await response.text()
                    if response.status != 200:
                        raise TtsError(_explain_http(response.status, body))
                    data = await response.json(content_type=None) if body else {}
        except aiohttp.ClientError as exc:
            raise TtsError(f"Не достучался до ElevenLabs: {exc}") from exc

        audio_b64 = data.get("audio_base64")
        if not audio_b64:
            raise TtsError("ElevenLabs не прислал звук")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(audio_b64))

        alignment = data.get("normalized_alignment") or data.get("alignment") or {}
        ends = alignment.get("character_end_times_seconds") or [0.0]
        duration = float(ends[-1]) if ends else 0.0
        words = words_from_alignment(alignment, text, duration)
        if words:
            duration = max(duration, words[-1].end)

        log.debug("Озвучено %s знаков → %.1f с", len(text), duration)
        return Speech(path=out_path, duration=duration, words=words)


def _explain_http(status: int, body: str) -> str:
    short = body[:200]
    if status == 401:
        return "ElevenLabs не принял ключ. Проверь ELEVENLABS_API_KEY в .env"
    if status == 402:
        return "На счету ElevenLabs кончились знаки"
    if status == 404:
        return "ElevenLabs не нашёл такой голос. Проверь ELEVENLABS_VOICE_ID"
    if status == 422:
        return f"ElevenLabs не понял запрос: {short}"
    if status == 429:
        return "ElevenLabs просит подождать — слишком часто обращаемся"
    return f"ElevenLabs ответил ошибкой {status}: {short}"
