"""Запуск ffmpeg и ffprobe с понятными логами."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Optional, Sequence

from app.config import config
from app.logs import get_logger

log = get_logger("ffmpeg")


class FFmpegError(RuntimeError):
    """ffmpeg отработал с ошибкой. В тексте — последние строки его вывода."""


def ffmpeg_available() -> bool:
    return shutil.which(config.ffmpeg) is not None


def ffprobe_available() -> bool:
    return shutil.which(config.ffprobe) is not None


def _tail(text: str, lines: int = 12) -> str:
    rows = [row for row in text.strip().splitlines() if row.strip()]
    return "\n".join(rows[-lines:])


async def run(args: Sequence[str], what: str = "операция", cwd: Optional[Path] = None) -> str:
    """Запускает команду, возвращает stdout. При ошибке кидает FFmpegError."""
    log.debug("Запускаю (%s): %s", what, " ".join(str(a) for a in args))
    proc = await asyncio.create_subprocess_exec(
        *[str(a) for a in args],
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
    )
    stdout, stderr = await proc.communicate()
    out = stdout.decode("utf-8", "replace")
    err = stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        log.error("Сбой: %s (код %s)\n%s", what, proc.returncode, _tail(err))
        raise FFmpegError(f"{what}: ffmpeg вернул ошибку\n{_tail(err, 6)}")
    return out


async def probe_image_size(path: Path) -> Optional[tuple[int, int]]:
    """Размер картинки через ffprobe. None, если не получилось."""
    if not ffprobe_available():
        return None
    try:
        raw = await run(
            [
                config.ffprobe, "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "json", str(path),
            ],
            what="чтение размера картинки",
        )
        streams = json.loads(raw).get("streams") or []
        if streams:
            return int(streams[0]["width"]), int(streams[0]["height"])
    except (FFmpegError, ValueError, KeyError, json.JSONDecodeError) as exc:
        log.warning("Не смог прочитать размер %s: %s", path.name, exc)
    return None


TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+\.?\d*)")
FRAME_RE = re.compile(r"frame=\s*(\d+)")


async def probe_duration(path: Path) -> float:
    """Длительность аудио или видео в секундах."""
    if ffprobe_available():
        raw = await run(
            [
                config.ffprobe, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            what=f"чтение длительности {path.name}",
        )
        try:
            return float(raw.strip())
        except ValueError:
            pass
    duration, _ = await measure_media(path)
    return duration


async def measure_media(path: Path) -> tuple[float, int]:
    """Длительность и число кадров — через сам ffmpeg, если ffprobe нет."""
    proc = await asyncio.create_subprocess_exec(
        config.ffmpeg, "-hide_banner", "-i", str(path), "-f", "null", "-",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    text = stderr.decode("utf-8", "replace")

    duration = 0.0
    times = TIME_RE.findall(text)
    if times:
        hours, minutes, seconds = times[-1]
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    frames = 0
    found = FRAME_RE.findall(text)
    if found:
        frames = int(found[-1])

    return duration, frames


async def upscale_image(src: Path, dst: Path, target_width: int) -> None:
    """Апскейл по ширине с сохранением пропорций, фильтр lanczos."""
    args = [
        config.ffmpeg, "-y", "-v", "error",
        "-i", str(src),
        "-vf", f"scale={target_width}:-2:flags=lanczos",
    ]
    if dst.suffix.lower() in (".jpg", ".jpeg"):
        args += ["-q:v", "2"]
    args.append(str(dst))
    await run(args, what=f"апскейл картинки {src.name}")
