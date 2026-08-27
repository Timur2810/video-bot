"""Проверочная «озвучка»: тишина нужной длины.

Нейросети не нужны — это режим для проверки всей цепочки (план, зум, сборка,
субтитры) на слабой машине или пока не настроен Kokoro. Длину куска считаем
по числу знаков, как у обычного диктора.
"""

from __future__ import annotations

from pathlib import Path

from app.config import config
from app.ff import run
from app.logs import get_logger
from app.tts.base import Speech, TtsProvider, distribute_words

log = get_logger("проверка-озвучки")

SAMPLE_RATE = 24000
CHARS_PER_SECOND = 14.5  # примерно так читает спокойный диктор по-английски


class StubProvider(TtsProvider):
    name = "stub"

    def voice_key(self) -> str:
        return f"stub|{CHARS_PER_SECOND}"

    def audio_suffix(self) -> str:
        return ".wav"

    async def synth(self, text: str, out_path: Path) -> Speech:
        duration = max(1.0, len(text) / CHARS_PER_SECOND)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        await run(
            [
                config.ffmpeg, "-y", "-v", "error",
                "-f", "lavfi",
                "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono",
                "-t", f"{duration:.3f}",
                str(out_path),
            ],
            what="проверочная озвучка",
        )
        log.debug("Проверочный кусок: %s знаков → %.1f с", len(text), duration)
        return Speech(path=out_path, duration=duration, words=distribute_words(text, duration))
