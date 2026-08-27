"""Выравнивание слов по звуку (forced alignment) через torchaudio.

Обычный whisper для караоке не годится: границы слов плавают на 100–200 мс,
и подсветка заметно опаздывает. Здесь мы не распознаём речь, а совмещаем
известный текст со звуком — так границы получаются точные.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Optional

from app.config import config
from app.logs import get_logger
from app.tts.base import Word, split_words

log = get_logger("выравнивание")

_state: dict[str, Any] = {}

# словарь MMS_FA: латинские буквы и апостроф
KEEP_RE = re.compile(r"[^a-z']")

DIGIT_RE = re.compile(r"\d")


class AlignError(RuntimeError):
    """Выравнивание не сработало."""


def normalize(word: str) -> str:
    """Слово → буквы, понятные модели. Пусто — значит выравнивать его не будем.

    Цифры пропускаем нарочно: «1943» звучит как «nineteen forty three», и если
    подсунуть модели буквы, поедет вся округа. Такому слову время посчитаем
    по соседям.
    """
    if DIGIT_RE.search(word):
        return ""
    lowered = word.lower().replace("\u2019", "'").replace("\u2014", " ").replace("\u2013", " ")
    return KEEP_RE.sub("", lowered)


def _load_models() -> tuple[Any, Any, Any, Any]:
    """Поднимает модель один раз и держит её в памяти."""
    if _state.get("ready"):
        return _state["bundle"], _state["model"], _state["tokenizer"], _state["aligner"]

    try:
        import torch  # noqa: F401
        import torchaudio
    except ImportError as exc:  # pragma: no cover — зависит от сервера
        raise AlignError(
            "Не установлены torch и torchaudio — без них не выровнять слова.\n"
            "Поставь: pip install -r requirements-kokoro.txt"
        ) from exc

    bundle = getattr(torchaudio.pipelines, config.align_bundle, None)
    if bundle is None:
        raise AlignError(f"В torchaudio нет модели «{config.align_bundle}»")

    log.info("Поднимаю модель выравнивания %s на %s (первый раз это долго)",
             config.align_bundle, config.align_device)
    model = bundle.get_model(with_star=False).to(config.align_device)
    _state.update(
        ready=True,
        bundle=bundle,
        model=model,
        tokenizer=bundle.get_tokenizer(),
        aligner=bundle.get_aligner(),
        torchaudio=torchaudio,
    )
    log.info("Модель выравнивания готова")
    return bundle, model, _state["tokenizer"], _state["aligner"]


def _align_sync(audio_path: Path, text: str) -> list[Word]:
    import torch
    import torchaudio

    bundle, model, tokenizer, aligner = _load_models()

    waveform, sample_rate = torchaudio.load(str(audio_path))
    if waveform.shape[0] > 1:
        waveform = waveform.mean(dim=0, keepdim=True)
    if sample_rate != bundle.sample_rate:
        waveform = torchaudio.functional.resample(waveform, sample_rate, bundle.sample_rate)

    words = split_words(text)
    normalized: list[str] = []
    kept: list[int] = []
    for index, word in enumerate(words):
        clean = normalize(word)
        if clean:
            normalized.append(clean)
            kept.append(index)

    if not normalized:
        raise AlignError("В тексте нет ни одного слова, которое можно выровнять")

    with torch.inference_mode():
        emission, _ = model(waveform.to(config.align_device))
        token_spans = aligner(emission[0], tokenizer(normalized))

    seconds_per_frame = waveform.size(1) / emission.size(1) / bundle.sample_rate

    aligned: dict[int, Word] = {}
    for spans, index in zip(token_spans, kept):
        start = float(spans[0].start) * seconds_per_frame
        end = float(spans[-1].end) * seconds_per_frame
        aligned[index] = Word(text=words[index], start=start, end=end)

    # слова, которые не удалось нормализовать (цифры, символы), вставляем в паузы
    out: list[Word] = []
    for index, word in enumerate(words):
        if index in aligned:
            out.append(aligned[index])
            continue
        previous_end = out[-1].end if out else 0.0
        next_start = next(
            (aligned[i].start for i in range(index + 1, len(words)) if i in aligned),
            previous_end,
        )
        out.append(Word(text=word, start=previous_end, end=max(previous_end, next_start)))

    return out


async def align_words(audio_path: Path, text: str) -> list[Word]:
    """Выравнивает слова по звуку. Тяжёлую часть уводим в отдельный поток."""
    return await asyncio.to_thread(_align_sync, audio_path, text)


async def warmup() -> None:
    try:
        await asyncio.to_thread(_load_models)
    except AlignError as exc:
        log.warning("Модель выравнивания не поднялась: %s", exc)
