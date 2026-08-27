"""Озвучка проекта по кускам: кэш, возобновление, прогресс."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

from app.config import config
from app.logs import get_logger
from app.projects import Project
from app.tts import get_provider
from app.tts.base import Speech, TtsError, Word
from app.tts.cache import lookup, make_key, store

log = get_logger("озвучка")

ProgressCallback = Callable[[int, int, str], Awaitable[None]]


@dataclass
class VoiceResult:
    total: int = 0
    fresh: int = 0          # озвучено заново
    from_cache: int = 0     # взято из кэша
    reused: int = 0         # уже лежало в проекте
    speech_seconds: float = 0.0
    error: Optional[str] = None
    failed_index: Optional[int] = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def total_seconds(self) -> float:
        """Длина всей дорожки вместе с паузами между кусками."""
        if self.total <= 0:
            return 0.0
        return self.speech_seconds + config.segment_pause * max(0, self.total - 1)


def segment_audio_path(project: Project, index: int, suffix: str) -> Path:
    return project.audio_dir / f"seg_{index:03d}{suffix}"


def _cleanup_old(project: Project, index: int, keep: Path) -> None:
    for item in project.audio_dir.glob(f"seg_{index:03d}.*"):
        if item != keep:
            item.unlink(missing_ok=True)


async def synthesize_project(
    project: Project,
    progress: ProgressCallback | None = None,
    force: bool = False,
    provider_name: str | None = None,
) -> VoiceResult:
    """Озвучивает все куски сценария. Уже озвученное не трогает.

    Ключ кэша — хэш от текста и настроек голоса, поэтому перестановка кусков
    ничего не сбрасывает, а смена голоса сбрасывает всё.
    """
    segments = project.data.get("segments") or []
    result = VoiceResult(total=len(segments))
    if not segments:
        result.error = "Сценария нет — сначала пришли текст."
        return result

    project.ensure_dirs()

    try:
        provider = get_provider(provider_name)
    except TtsError as exc:
        result.error = str(exc)
        return result

    voice_key = provider.voice_key()
    suffix = provider.audio_suffix()

    for index, record in enumerate(segments):
        text = record.get("text") or ""
        target = segment_audio_path(project, index, suffix)
        relative = str(target.relative_to(project.dir))

        # 1) уже готово в проекте
        if (
            not force
            and record.get("voice_key") == voice_key
            and record.get("audio") == relative
            and record.get("duration")
            and target.exists()
        ):
            result.reused += 1
            result.speech_seconds += float(record["duration"])
            continue

        key = make_key(text, provider.name, voice_key)

        # 2) есть в кэше
        entry = None if force else lookup(key)
        if entry is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            if entry.audio.suffix != suffix:
                target = segment_audio_path(project, index, entry.audio.suffix)
                relative = str(target.relative_to(project.dir))
            shutil.copy2(entry.audio, target)
            words = entry.words
            duration = entry.duration
            result.from_cache += 1
            log.info("Кусок %s/%s взят из кэша (%.1f с)", index + 1, len(segments), duration)
        else:
            # 3) озвучиваем заново
            if progress:
                await progress(index + 1, len(segments), "озвучиваю")
            tmp = project.tmp_dir / f"tts_{index:03d}{suffix}"
            try:
                speech: Speech = await provider.synth(text, tmp)
            except TtsError as exc:
                result.error = str(exc)
                result.failed_index = index
                project.save()
                log.error("Озвучка куска %s не удалась: %s", index + 1, exc)
                return result
            except Exception as exc:  # noqa: BLE001
                result.error = f"Неожиданная ошибка при озвучке куска {index + 1}: {exc}"
                result.failed_index = index
                project.save()
                log.exception("Озвучка куска %s упала", index + 1)
                return result

            entry = store(key, speech)
            shutil.copy2(entry.audio, target)
            tmp.unlink(missing_ok=True)
            words = speech.words
            duration = speech.duration
            result.fresh += 1
            log.info("Кусок %s/%s озвучен (%.1f с)", index + 1, len(segments), duration)

        _cleanup_old(project, index, target)

        record["audio"] = relative
        record["duration"] = round(float(duration), 3)
        record["words"] = [word.to_list() for word in words]
        record["voice_key"] = voice_key
        record["cache_key"] = key
        result.speech_seconds += float(duration)
        project.save()  # сохраняем после каждого куска: упадём — продолжим отсюда

    # лишние файлы от прошлых, более длинных сценариев
    for item in project.audio_dir.glob("seg_*.*"):
        try:
            index = int(item.stem.split("_")[1])
        except (IndexError, ValueError):
            continue
        if index >= len(segments):
            item.unlink(missing_ok=True)

    log.info(
        "Озвучка готова: заново %s, из кэша %s, было %s, речи %.1f с",
        result.fresh, result.from_cache, result.reused, result.speech_seconds,
    )
    return result


def segment_words(record: dict) -> list[Word]:
    return [Word.from_list(row) for row in (record.get("words") or [])]


def all_ready(project: Project) -> bool:
    segments = project.data.get("segments") or []
    if not segments:
        return False
    for record in segments:
        if not record.get("duration") or not record.get("audio"):
            return False
        if not (project.dir / record["audio"]).exists():
            return False
    return True
