"""Сухой прогон: озвучиваем куски, считаем длительности, показываем отчёт."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from app.config import config
from app.handlers.common import require_project
from app.logs import get_logger
from app.progress import Progress, human_minutes, human_time
from app.projects import Project
from app.script import parse_script
from app.timeline import Slot, build_timeline, total_seconds, unique_images
from app.tts import get_provider
from app.tts.base import TtsError
from app.voice import synthesize_project

log = get_logger("план")
router = Router(name="план")

MAX_MESSAGE_LINES = 60


def check_script(project: Project) -> list[str]:
    """Проверяет, что сценарий всё ещё сходится с картинками."""
    raw = (project.data.get("script") or {}).get("raw") or ""
    if not raw.strip():
        return ["Сценария ещё нет. Пришли его командой /text."]
    numbers = [item["n"] for item in project.images]
    result = parse_script(raw, numbers)
    return result.errors


def format_plan(slots: list[Slot]) -> list[str]:
    rows: list[str] = []
    for slot in slots:
        mark = ""
        if slot.too_short:
            mark = "  ⚠ слишком коротко"
        elif slot.too_long:
            mark = "  ⚠ слишком длинно"
        rows.append(
            f"[{slot.image}]".ljust(6)
            + f"{human_time(slot.start)}–{human_time(slot.end)}".ljust(14)
            + f"{slot.display:.0f} с".rjust(5)
            + mark
        )
    return rows


@router.message(Command("plan"))
async def cmd_plan(message: Message) -> None:
    project = await require_project(message)
    if project is None:
        return

    errors = check_script(project)
    if errors:
        await message.answer("Так рендерить нельзя:\n\n" + "\n\n".join(errors))
        return

    segments = project.data.get("segments") or []
    try:
        provider = get_provider()
    except TtsError as exc:
        await message.answer(str(exc))
        return

    progress = Progress(message, f"Сухой прогон, кусков {len(segments)}")
    await progress.start(f"движок озвучки: {provider.name}\nготовлю…")

    async def on_progress(done: int, total: int, note: str) -> None:
        await progress.update(done, total, note)

    result = await synthesize_project(project, progress=on_progress)

    if not result.ok:
        await progress.finish("не получилось")
        text = f"Озвучка сломалась на куске {(result.failed_index or 0) + 1}.\n\n{result.error}"
        if result.fresh or result.from_cache:
            text += "\n\nЧто успел — сохранил. Запусти /plan ещё раз, продолжу с этого места."
        await message.answer(text)
        return

    await progress.finish(
        f"озвучка готова за {human_minutes(progress.elapsed)}\n"
        f"заново {result.fresh}, из кэша {result.from_cache}, было {result.reused}"
    )

    slots = build_timeline(project)
    rows = format_plan(slots)
    total = total_seconds(slots)
    short = sum(1 for slot in slots if slot.too_short)
    long = sum(1 for slot in slots if slot.too_long)

    footer = [
        "",
        f"Итого: {human_time(total)} · кусков {len(slots)} · разных картинок {len(unique_images(slots))}",
    ]
    if short or long:
        parts = []
        if short:
            parts.append(f"слишком коротких {short} (меньше {config.warn_short_seconds:.0f} с)")
        if long:
            parts.append(f"слишком длинных {long} (больше {config.warn_long_seconds:.0f} с)")
        footer.append("⚠ " + ", ".join(parts))
        footer.append("Это не мешает рендеру — просто посмотри, так ли задумано.")
    else:
        footer.append("Все куски по длине нормальные.")
    footer.append("")
    footer.append("Если всё нравится — запускай /render")

    body = "\n".join(rows + footer)

    if len(rows) > MAX_MESSAGE_LINES or len(body) > 3800:
        await message.answer_document(
            BufferedInputFile(body.encode("utf-8"), filename="plan.txt"),
            caption="\n".join(footer).strip(),
        )
    else:
        await message.answer(f"<pre>{body}</pre>")

    log.info(
        "План проекта «%s»: %s кусков, %.1f с, коротких %s, длинных %s",
        project.title, len(slots), total, short, long,
    )


@router.message(Command("cache"))
async def cmd_cache(message: Message, command: CommandObject) -> None:
    """Показать или почистить кэш озвучки."""
    from app.storage import human_size
    from app.tts import cache as tts_cache

    arg = (command.args or "").strip().lower()
    if arg in ("clear", "очистить", "да"):
        removed = tts_cache.clear()
        await message.answer(
            f"Кэш озвучки очищен, удалено файлов: {removed}.\n"
            "Следующий /plan озвучит всё заново."
        )
        return

    size = tts_cache.size_bytes()
    files = sum(1 for item in tts_cache.cache_dir().iterdir() if item.suffix == ".json")
    await message.answer(
        f"В кэше озвучки кусков: {files}, занято {human_size(size)}.\n"
        "Очистить: <code>/cache clear</code>"
    )
