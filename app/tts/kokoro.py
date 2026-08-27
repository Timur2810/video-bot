"""Озвучка Kokoro — локально на сервере, без интернета и без оплаты."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app.config import config
from app.logs import get_logger
from app.tts.align import AlignError, align_words
from app.tts.base import Speech, TtsError, TtsProvider, distribute_words

log = get_logger("kokoro")

SAMPLE_RATE = 24000
_pipeline: dict[str, Any] = {}


class KokoroProvider(TtsProvider):
    name = "kokoro"

    def voice_key(self) -> str:
        return f"kokoro|{config.kokoro_voice}|{config.kokoro_speed}|{config.align_bundle}"

    def audio_suffix(self) -> str:
        return ".wav"

    # ---------- тяжёлая часть, крутится в отдельном потоке ----------
    def _get_pipeline(self) -> Any:
        if "pipeline" in _pipeline:
            return _pipeline["pipeline"]
        try:
            from kokoro import KPipeline
        except ImportError as exc:
            raise TtsError(
                "Не установлен Kokoro.\n"
                "Поставь на сервере: pip install -r requirements-kokoro.txt"
            ) from exc

        log.info("Поднимаю Kokoro, голос %s (первый раз это долго)", config.kokoro_voice)
        # 'a' — американский английский
        _pipeline["pipeline"] = KPipeline(lang_code="a", device=config.kokoro_device)
        log.info("Kokoro готов")
        return _pipeline["pipeline"]

    def _generate(self, text: str, out_path: Path) -> float:
        try:
            import numpy as np
            import soundfile as sf
        except ImportError as exc:
            raise TtsError(
                "Не установлены numpy и soundfile.\n"
                "Поставь: pip install -r requirements-kokoro.txt"
            ) from exc

        pipeline = self._get_pipeline()
        chunks: list[Any] = []
        for result in pipeline(text, voice=config.kokoro_voice, speed=config.kokoro_speed):
            audio = result[2] if isinstance(result, tuple) else getattr(result, "audio", None)
            if audio is None:
                continue
            if hasattr(audio, "detach"):
                audio = audio.detach().cpu().numpy()
            chunks.append(np.asarray(audio, dtype="float32"))

        if not chunks:
            raise TtsError("Kokoro не выдал звук для этого куска текста")

        audio = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_path), audio, SAMPLE_RATE)
        return len(audio) / SAMPLE_RATE

    # ---------- то, что видит остальной код ----------
    async def synth(self, text: str, out_path: Path) -> Speech:
        duration = await asyncio.to_thread(self._generate, text, out_path)

        try:
            words = await align_words(out_path, text)
            log.debug("Слова выровнены: %s шт за %.1f с", len(words), duration)
        except (AlignError, Exception) as exc:  # noqa: BLE001 — выравнивание не должно ронять озвучку
            log.warning(
                "Выравнивание не сработало (%s). Тайминги слов посчитаю приблизительно — "
                "караоке будет чуть плавать.", exc,
            )
            words = distribute_words(text, duration)

        return Speech(path=out_path, duration=duration, words=words)

    async def warmup(self) -> None:
        await asyncio.to_thread(self._get_pipeline)
        from app.tts.align import warmup as align_warmup
        await align_warmup()
