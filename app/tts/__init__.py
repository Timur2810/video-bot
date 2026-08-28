"""Выбор провайдера озвучки. Меняется строкой TTS_PROVIDER в .env."""

from __future__ import annotations

from app.config import config
from app.logs import get_logger
from app.tts.base import Speech, TtsError, TtsProvider, Word

log = get_logger("озвучка")

_cached: dict[str, TtsProvider] = {}

KNOWN = ("edge", "kokoro", "elevenlabs", "stub")


def get_provider(name: str | None = None) -> TtsProvider:
    key = (name or config.tts_provider or "kokoro").lower()

    if key in _cached:
        return _cached[key]

    if key == "edge":
        from app.tts.edge import EdgeProvider
        provider: TtsProvider = EdgeProvider()
    elif key == "kokoro":
        from app.tts.kokoro import KokoroProvider
        provider = KokoroProvider()
    elif key == "elevenlabs":
        from app.tts.elevenlabs import ElevenLabsProvider
        provider = ElevenLabsProvider()
    elif key == "stub":
        from app.tts.stub import StubProvider
        provider = StubProvider()
    else:
        raise TtsError(
            f"Непонятный движок озвучки «{key}». "
            f"В .env в строке TTS_PROVIDER должно быть одно из: {', '.join(KNOWN)}"
        )

    _cached[key] = provider
    log.info("Движок озвучки: %s", provider.name)
    return provider


__all__ = ["get_provider", "Speech", "TtsError", "TtsProvider", "Word", "KNOWN"]
