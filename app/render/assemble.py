"""Проход Б: склейка клипов с переходами, звуком и субтитрами.

Один вызов ffmpeg. Считается быстро — минуты, а не десятки минут.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional, Sequence

from app.config import config
from app.ff import measure_media, run
from app.logs import get_logger
from app.projects import Project
from app.render.clips import ClipPlan
from app.render.plan import FramePlan
from app.timeline import Slot

log = get_logger("сборка")

AUDIO_FORMAT = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"


async def build_audio_track(project: Project, slots: Sequence[Slot]) -> Path:
    """Склеивает куски озвучки в одну дорожку, вставляя паузы между ними."""
    if not slots:
        raise ValueError("Нет ни одного куска озвучки")

    out = project.audio_dir / "track.m4a"
    out.parent.mkdir(parents=True, exist_ok=True)

    args: list[str] = [config.ffmpeg, "-y", "-v", "error"]
    for slot in slots:
        args += ["-i", str(project.dir / slot.audio)]

    parts: list[str] = []
    labels: list[str] = []
    for index, slot in enumerate(slots):
        label = f"a{index}"
        if slot.pause > 0:
            parts.append(f"[{index}:a]{AUDIO_FORMAT},apad=pad_dur={slot.pause:.3f}[{label}]")
        else:
            parts.append(f"[{index}:a]{AUDIO_FORMAT}[{label}]")
        labels.append(f"[{label}]")

    parts.append("".join(labels) + f"concat=n={len(slots)}:v=0:a=1[out]")

    args += [
        "-filter_complex", ";".join(parts),
        "-map", "[out]",
        "-c:a", "aac", "-b:a", "192k",
        str(out),
    ]

    started = time.monotonic()
    await run(args, what="склейка звуковой дорожки")
    duration, _ = await measure_media(out)
    log.info(
        "Звуковая дорожка готова: %.2f с, собрана за %.1f с",
        duration, time.monotonic() - started,
    )
    return out


def build_video_filter(plans: Sequence[ClipPlan], frame_plan: FramePlan,
                       subtitles: Optional[str]) -> str:
    """Цепочка переходов: клип за клипом, каждый следующий вплывает растворением."""
    fade_seconds = frame_plan.fade / frame_plan.fps
    parts: list[str] = []
    current = "0:v"

    for index in range(1, len(plans)):
        offset = frame_plan.offsets[index - 1] / frame_plan.fps
        label = f"x{index}"
        parts.append(
            f"[{current}][{index}:v]"
            f"xfade=transition=fade:duration={fade_seconds:.3f}:offset={offset:.3f}"
            f"[{label}]"
        )
        current = label

    tail = "format=yuv420p"
    if subtitles:
        tail = f"subtitles={subtitles},{tail}"
    parts.append(f"[{current}]{tail}[vout]")

    return ";".join(parts)


async def render_pass_b(
    project: Project,
    plans: Sequence[ClipPlan],
    frame_plan: FramePlan,
    track: Path,
    subtitles: Optional[Path] = None,
    out_path: Optional[Path] = None,
) -> tuple[Path, float, int]:
    """Собирает финальное видео. Возвращает файл, его длину и число кадров."""
    if not plans:
        raise ValueError("Нет ни одного клипа")

    out = out_path or (project.render_dir / "final.mp4")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")

    subs_name = None
    if subtitles is not None:
        # ffmpeg плохо переваривает пути с кавычками и кириллицей внутри фильтра,
        # поэтому запускаем его прямо в папке рендера и передаём короткое имя
        subs_name = subtitles.name

    args: list[str] = [config.ffmpeg, "-y", "-v", "error"]
    for plan in plans:
        args += ["-i", str(plan.path)]
    args += ["-i", str(track)]

    args += [
        "-filter_complex", build_video_filter(plans, frame_plan, subs_name),
        "-map", "[vout]",
        "-map", f"{len(plans)}:a",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-crf", str(config.render_crf_final),
        "-preset", config.render_preset_final,
        "-r", str(config.fps),
        "-c:a", "copy",
        "-t", f"{frame_plan.total_seconds:.3f}",
        "-movflags", "+faststart",
        str(tmp),
    ]

    started = time.monotonic()
    await run(args, what="сборка видео", cwd=out.parent)
    tmp.replace(out)

    duration, frames = await measure_media(out)
    spent = time.monotonic() - started
    log.info(
        "Видео собрано за %.1f с: %.2f с, кадров %s (ждали %s)",
        spent, duration, frames, frame_plan.total,
    )
    return out, duration, frames
