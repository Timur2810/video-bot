"""Разбор сценария: маркеры картинок и куски текста между ними."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from app.logs import get_logger
from app.storage import text_sha256

log = get_logger("сценарий")

# Маркер на отдельной строке: [7]
# Терпим и такой вариант: [7] Зевс родился... — текст с той же строки
MARKER_RE = re.compile(r"^\s*\[\s*(\d+)\s*\]\s*(.*)$")


@dataclass
class Segment:
    index: int
    image: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "i": self.index,
            "image": self.image,
            "text": self.text,
            "chars": len(self.text),
            "text_hash": text_sha256(self.text),
        }


@dataclass
class ParseResult:
    segments: list[Segment] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.segments)

    @property
    def used_images(self) -> list[int]:
        seen: list[int] = []
        for segment in self.segments:
            if segment.image not in seen:
                seen.append(segment.image)
        return sorted(seen)


def _clean(text: str) -> str:
    """Убираем лишние пробелы, но оставляем абзацы."""
    lines = [line.strip() for line in text.strip().splitlines()]
    out: list[str] = []
    for line in lines:
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    return "\n".join(out).strip()


def parse_script(raw: str, available_images: Sequence[int]) -> ParseResult:
    """Режет сценарий на сегменты по маркерам [N].

    Одна и та же картинка может встречаться сколько угодно раз — это нормально.
    """
    result = ParseResult()
    available = set(available_images)

    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        result.errors.append("Сценарий пустой.")
        return result

    current_image: int | None = None
    buffer: list[str] = []
    preamble: list[str] = []
    chunks: list[tuple[int, str, int]] = []  # картинка, текст, номер строки маркера
    marker_line = 0

    def flush() -> None:
        if current_image is not None:
            chunks.append((current_image, "\n".join(buffer), marker_line))

    for line_no, line in enumerate(raw.split("\n"), start=1):
        match = MARKER_RE.match(line)
        if match:
            flush()
            current_image = int(match.group(1))
            marker_line = line_no
            tail = match.group(2).strip()
            buffer = [tail] if tail else []
        elif current_image is None:
            if line.strip():
                preamble.append(line.strip())
        else:
            buffer.append(line)
    flush()

    if not chunks:
        result.errors.append(
            "В сценарии нет ни одного маркера картинки. "
            "Маркер — это номер в квадратных скобках на отдельной строке, например [7]."
        )
        return result

    if preamble:
        head = preamble[0][:60]
        result.errors.append(
            f"Сценарий начинается с текста без маркера: «{head}…»\n"
            "Перед первым куском текста поставь маркер картинки, например [1]."
        )

    missing: list[int] = []
    empty: list[int] = []

    for index, (image, text, line_no) in enumerate(chunks):
        cleaned = _clean(text)
        if image not in available:
            if image not in missing:
                missing.append(image)
        if not cleaned:
            empty.append(line_no)
        result.segments.append(Segment(index=index, image=image, text=cleaned))

    if missing:
        numbers = ", ".join(str(n) for n in sorted(missing))
        biggest = max(available) if available else 0
        result.errors.append(
            f"В сценарии есть маркеры на картинки, которых нет: {numbers}.\n"
            f"Сейчас в проекте картинки с 1 по {biggest}."
        )

    if empty:
        lines = ", ".join(str(n) for n in empty)
        result.errors.append(
            f"После маркера нет текста (строки: {lines}). Озвучивать нечего."
        )

    unused = sorted(available - set(seg.image for seg in result.segments))
    if unused:
        result.warnings.append(
            "Эти картинки нигде не используются: " + ", ".join(str(n) for n in unused)
        )

    repeated = [
        image for image in result.used_images
        if sum(1 for seg in result.segments if seg.image == image) > 1
    ]
    if repeated:
        result.warnings.append(
            "Повторяются (это нормально): " + ", ".join(str(n) for n in repeated)
        )

    if result.errors:
        result.segments = []

    log.info(
        "Сценарий разобран: сегментов %s, ошибок %s, предупреждений %s",
        len(result.segments), len(result.errors), len(result.warnings),
    )
    return result


def merge_segments(old: Iterable[dict[str, Any]], new: Sequence[Segment]) -> list[dict[str, Any]]:
    """Склеивает новые сегменты со старыми, сохраняя уже готовую озвучку.

    Ключ — хэш текста: если текст куска не менялся, его озвучка остаётся,
    даже если кусок переехал в другое место сценария.
    """
    by_hash: dict[str, dict[str, Any]] = {}
    for item in old:
        key = item.get("text_hash")
        if key and item.get("audio"):
            by_hash.setdefault(key, item)

    merged: list[dict[str, Any]] = []
    for segment in new:
        record = segment.to_dict()
        previous = by_hash.get(record["text_hash"])
        if previous:
            for field_name in ("audio", "duration", "words", "voice_key"):
                if field_name in previous:
                    record[field_name] = previous[field_name]
        merged.append(record)
    return merged


def format_preview(segments: Sequence[Segment], limit: int = 12) -> str:
    """Короткий человекочитаемый разбор для сообщения в Телеграм."""
    rows: list[str] = []
    for segment in segments[:limit]:
        snippet = segment.text.replace("\n", " ")
        if len(snippet) > 48:
            snippet = snippet[:47] + "…"
        rows.append(f"[{segment.image}] {snippet}")
    if len(segments) > limit:
        rows.append(f"… и ещё {len(segments) - limit}")
    return "\n".join(rows)
