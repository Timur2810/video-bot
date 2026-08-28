"""Проход А: из каждой картинки делаем клип с медленным зумом.

Это тяжёлая часть рендера. Каждый клип считается отдельно и запоминается
по хэшу, поэтому упавший рендер продолжается с места падения, а не с начала.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Sequence

from app.config import config
from app.ff import run
from app.logs import get_logger
from app.projects import Project
from app.storage import text_sha256
from app.timeline import Slot

log = get_logger("зум")

ProgressCallback = Callable[[int, int], Awaitable[None]]

DIRECTION_NAMES = {
    "in": "приближение",
    "out": "отдаление",
    "none": "без зума",
}

# 16:9 по центру: лишнее по краям обрезаем
CROP_16_9 = "crop='min(iw,ih*16/9)':'min(ih,iw*9/16)'"


@dataclass
class ClipPlan:
    """Что нужно сделать с одним клипом."""

    index: int
    image: int
    image_path: Path
    frames: int
    direction: str          # "in" — приближение, "out" — отдаление
    hash: str
    path: Path

    @property
    def seconds(self) -> float:
        return self.frames / config.fps

    @property
    def exists(self) -> bool:
        return self.path.exists() and self.path.stat().st_size > 0


STATIC = "none"


def clip_direction(index: int, every: int | None = None) -> str:
    """Кому шевелиться, а кому стоять.

    Зум на каждой картинке смотрится однообразно, поэтому двигается только
    каждая N-я, и у них чередуется приближение с отдалением.
    """
    step = config.zoom_every if every is None else every
    if step <= 0:
        return STATIC
    if index % step != 0:
        return STATIC
    return "in" if (index // step) % 2 == 0 else "out"


def render_settings() -> dict[str, Any]:
    return {
        "w": config.video_width,
        "h": config.video_height,
        "fps": config.fps,
        "zoom_max": config.zoom_max,
        "prescale": config.zoom_prescale_width,
        "crf": config.render_crf_clip,
        "preset": config.render_preset_clip,
    }


def clip_hash(image_sha: str, frames: int, direction: str) -> str:
    """Хэш от картинки, длительности и направления зума — плюс параметры видео.

    Совпал — клип уже готов, считать заново не надо.
    """
    settings = render_settings()
    return text_sha256(
        image_sha,
        str(frames),
        direction,
        f"{settings['w']}x{settings['h']}@{settings['fps']}",
        f"{settings['zoom_max']}|{settings['prescale']}|{settings['crf']}|{settings['preset']}",
    )


def build_clip_plans(project: Project, slots: Sequence[Slot], frame_plan: Sequence[int]) -> list[ClipPlan]:
    """Составляет список клипов: какой картинке сколько кадров и куда зумить."""
    plans: list[ClipPlan] = []
    for slot, frames in zip(slots, frame_plan):
        record = project.image_by_number(slot.image)
        if record is None:
            raise ValueError(f"В проекте нет картинки №{slot.image}")
        image_path = project.images_dir / record["file"]
        direction = clip_direction(slot.index)
        plans.append(
            ClipPlan(
                index=slot.index,
                image=slot.image,
                image_path=image_path,
                frames=frames,
                direction=direction,
                hash=clip_hash(record.get("sha256", ""), frames, direction),
                path=project.clips_dir / f"clip_{slot.index:03d}.mp4",
            )
        )
    return plans


def zoom_expression(direction: str, frames: int) -> str:
    """Ровный линейный зум без накопления ошибки.

    Через zoom+шаг картинка на медленном зуме дёргается, поэтому считаем
    масштаб прямо от номера кадра.
    """
    span = max(1, frames - 1)
    amount = config.zoom_max - 1.0
    if direction == "out":
        return f"{config.zoom_max:.4f}-{amount:.4f}*on/{span}"
    return f"1+{amount:.4f}*on/{span}"


def build_filter(plan: ClipPlan) -> str:
    if plan.direction == STATIC:
        # неподвижный кадр: гигантский апскейл ни к чему, сразу в размер кадра
        return (
            f"{CROP_16_9},"
            f"scale={config.video_width}:{config.video_height}:flags=lanczos,"
            f"format=yuv420p"
        )

    zoom = zoom_expression(plan.direction, plan.frames)
    return (
        f"{CROP_16_9},"
        f"scale={config.zoom_prescale_width}:-2:flags=lanczos,"
        f"zoompan=z='{zoom}'"
        f":d={plan.frames}"
        f":x='iw/2-(iw/zoom/2)'"
        f":y='ih/2-(ih/zoom/2)'"
        f":s={config.video_width}x{config.video_height}"
        f":fps={config.fps},"
        f"format=yuv420p"
    )


async def render_clip(plan: ClipPlan) -> float:
    """Рендерит один клип. Возвращает, сколько секунд это заняло."""
    plan.path.parent.mkdir(parents=True, exist_ok=True)
    tmp = plan.path.with_suffix(".part.mp4")
    started = time.monotonic()

    args = [config.ffmpeg, "-y", "-v", "error"]
    if plan.direction == STATIC:
        # zoompan сам размножает единственный кадр, а тут нужен обычный повтор
        args += ["-loop", "1", "-framerate", str(config.fps)]

    await run(
        args + [
            "-i", str(plan.image_path),
            "-vf", build_filter(plan),
            "-frames:v", str(plan.frames),
            "-r", str(config.fps),
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-crf", str(config.render_crf_clip),
            "-preset", config.render_preset_clip,
            "-an",
            str(tmp),
        ],
        what=f"зум клипа {plan.index + 1}",
    )
    tmp.replace(plan.path)

    spent = time.monotonic() - started
    log.info(
        "Клип %s готов: картинка №%s, %.1f с, %s, посчитан за %.1f с",
        plan.index + 1, plan.image, plan.seconds, DIRECTION_NAMES[plan.direction], spent,
    )
    return spent


def saved_hashes(project: Project) -> dict[int, str]:
    out: dict[int, str] = {}
    for item in project.data.get("clips") or []:
        out[int(item["i"])] = str(item.get("hash", ""))
    return out


def remember_clip(project: Project, plan: ClipPlan) -> None:
    clips = project.data.setdefault("clips", [])
    row = {
        "i": plan.index,
        "image": plan.image,
        "frames": plan.frames,
        "direction": plan.direction,
        "hash": plan.hash,
        "file": str(plan.path.relative_to(project.dir)),
    }
    for existing in clips:
        if int(existing.get("i", -1)) == plan.index:
            existing.update(row)
            break
    else:
        clips.append(row)
    clips.sort(key=lambda item: item["i"])
    project.save()


def pending_clips(project: Project, plans: Sequence[ClipPlan]) -> list[ClipPlan]:
    """Какие клипы придётся считать: остальные уже готовы и совпали по хэшу."""
    known = saved_hashes(project)
    pending: list[ClipPlan] = []
    for plan in plans:
        if plan.exists and known.get(plan.index) == plan.hash:
            continue
        pending.append(plan)
    return pending


def cleanup_extra_clips(project: Project, plans: Sequence[ClipPlan]) -> None:
    """Убирает клипы от прошлых, более длинных сценариев."""
    keep = {plan.path.name for plan in plans}
    for item in project.clips_dir.glob("clip_*.mp4"):
        if item.name not in keep:
            item.unlink(missing_ok=True)
    project.data["clips"] = [
        row for row in (project.data.get("clips") or [])
        if int(row.get("i", -1)) < len(plans)
    ]


async def render_pass_a(
    project: Project,
    plans: Sequence[ClipPlan],
    progress: ProgressCallback | None = None,
    only: Optional[Sequence[ClipPlan]] = None,
) -> float:
    """Считает все нужные клипы. Возвращает суммарное время работы."""
    todo = list(only if only is not None else pending_clips(project, plans))
    total = len(todo)
    spent = 0.0

    for number, plan in enumerate(todo, start=1):
        if progress:
            await progress(number, total)
        spent += await render_clip(plan)
        remember_clip(project, plan)

    return spent
