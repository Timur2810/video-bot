"""Караоке-субтитры в формате ASS: подсвечивается слово, которое звучит сейчас."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app.config import config
from app.logs import get_logger
from app.timeline import Slot
from app.tts.base import Word

log = get_logger("субтитры")

# после этих знаков строку лучше разорвать — фраза заканчивается
BREAK_AFTER = re.compile(r"[.!?…:;]$")
SOFT_BREAK = re.compile(r"[,—–]$")

LEAD_IN = 0.12    # на сколько строка появляется раньше первого слова
LEAD_OUT = 0.20   # и сколько висит после последнего
MIN_EVENT = 0.04  # совсем короткие вспышки на экране не нужны


def ass_color(rgb: str) -> str:
    """RRGGBB → &HAABBGGRR, как принято в ASS."""
    value = rgb.strip().lstrip("#")
    if len(value) != 6:
        return "&H00FFFFFF"
    red, green, blue = value[0:2], value[2:4], value[4:6]
    return f"&H00{blue}{green}{red}".upper()


def ass_time(seconds: float) -> str:
    """Секунды → 0:00:12.34"""
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    rest = seconds % 60
    return f"{hours}:{minutes:02d}:{rest:05.2f}"


def escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


@dataclass
class Event:
    """Одна надпись на экране: с какой по какую секунду и что написано."""

    start: float
    end: float
    text: str

    def to_dialogue(self) -> str:
        return (
            f"Dialogue: 0,{ass_time(self.start)},{ass_time(self.end)},"
            f"Karaoke,,0,0,0,,{self.text}"
        )


@dataclass
class Line:
    """Строка субтитров: несколько слов, которые висят вместе."""

    words: list[Word]

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def end(self) -> float:
        return self.words[-1].end


def group_words(words: Sequence[Word], per_line: int) -> list[Line]:
    """Режет поток слов на строки по 3–5 слов, стараясь рвать по знакам препинания."""
    lines: list[Line] = []
    buffer: list[Word] = []
    minimum = max(1, per_line - 1)

    for word in words:
        buffer.append(word)
        hard = BREAK_AFTER.search(word.text) is not None
        soft = SOFT_BREAK.search(word.text) is not None
        if hard or (soft and len(buffer) >= minimum) or len(buffer) >= per_line:
            lines.append(Line(words=buffer))
            buffer = []

    if buffer:
        lines.append(Line(words=buffer))

    # одинокое слово на экране смотрится плохо — приклеиваем к соседней строке
    merged: list[Line] = []
    for line in lines:
        if (
            len(line.words) == 1
            and merged
            and len(merged[-1].words) + 1 <= per_line + 2
        ):
            merged[-1].words.extend(line.words)
        else:
            merged.append(line)

    return merged


def header() -> str:
    highlight = ass_color(config.subs_highlight)
    return "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {config.video_width}",
        f"PlayResY: {config.video_height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Karaoke,{config.subs_font},{config.subs_size},&H00FFFFFF,{highlight},"
        f"&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,{config.subs_outline},2,2,80,80,"
        f"{config.subs_margin},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ])


def render_line(line: Line, offset: float, highlight: str) -> list[Event]:
    """Одна строка = несколько событий: по одному на каждое подсвеченное слово.

    Так подсвечивается ровно то слово, которое звучит, а не вся строка целиком.
    """
    events: list[Event] = []
    count = len(line.words)

    for index, word in enumerate(line.words):
        start = word.start if index else word.start - LEAD_IN
        if index + 1 < count:
            end = line.words[index + 1].start
        else:
            end = word.end + LEAD_OUT

        if end <= start:
            end = start + 0.05

        parts: list[str] = []
        for position, item in enumerate(line.words):
            text = escape(item.text)
            if position == index:
                parts.append(f"{{\\c{highlight}&}}{text}{{\\c&H00FFFFFF&}}")
            else:
                parts.append(text)

        events.append(Event(start=offset + start, end=offset + end, text=" ".join(parts)))

    return events


def tidy(events: list[Event]) -> list[Event]:
    """Разводит события во времени, чтобы на экране всегда была одна строка.

    Если строки перекрываются хоть на десятую долю секунды, libass показывает
    их в два ряда, а потом нижняя прыгает вниз. Поэтому конец каждого события
    подрезаем по началу следующего.
    """
    events.sort(key=lambda item: (item.start, item.end))

    for current, following in zip(events, events[1:]):
        if current.end > following.start:
            current.end = following.start

    return [item for item in events if item.end - item.start >= MIN_EVENT]


def build_ass(slots: Sequence[Slot], out_path: Path) -> Path:
    """Собирает файл субтитров для всего ролика."""
    highlight = ass_color(config.subs_highlight)
    events: list[Event] = []
    lines_count = 0

    for slot in slots:
        if not slot.words:
            continue
        for line in group_words(slot.words, config.subs_words):
            lines_count += 1
            events.extend(render_line(line, slot.start, highlight))

    events = tidy(events)
    body = "\n".join(event.to_dialogue() for event in events)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header() + "\n" + body + "\n", encoding="utf-8")

    log.info(
        "Субтитры готовы: строк %s, событий %s, файл %s",
        lines_count, len(events), out_path.name,
    )
    return out_path
