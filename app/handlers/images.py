"""Приём картинок: файлами (правильно) и сжатыми фото (с предупреждением)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.config import config
from app.handlers.common import send_contact_sheets
from app.imaging import ALLOWED_EXT, add_image, replace_image
from app.logs import get_logger
from app.projects import Project, get_active_project, load_project
from app.storage import read_json, write_json_atomic

log = get_logger("приём")
router = Router(name="картинки")

# Telegram отдаёт боту файлы не больше 20 МБ
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024


@dataclass
class Batch:
    """Накопитель пачки картинок: пока летят файлы, копим, потом отчитываемся разом."""

    chat_id: int
    slug: str
    added: list[int] = field(default_factory=list)
    narrow: list[int] = field(default_factory=list)
    photos: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)
    timer: asyncio.Task | None = None


_batches: dict[int, Batch] = {}
_lock = asyncio.Lock()


def _pending_replace() -> int | None:
    """Какую картинку ждём на замену. Хранится на диске — переживает перезапуск."""
    state = read_json(config.state_file, default={}) or {}
    value = state.get("replace_number")
    return int(value) if value else None


def _set_pending_replace(number: int | None) -> None:
    state = read_json(config.state_file, default={}) or {}
    state["replace_number"] = number
    write_json_atomic(config.state_file, state)


def _looks_like_image(file_name: str, mime: str | None) -> bool:
    if mime and mime.startswith("image/"):
        return True
    lowered = (file_name or "").lower()
    return any(lowered.endswith(ext) for ext in ALLOWED_EXT)


async def _finish_batch(message: Message, chat_id: int) -> None:
    """Срабатывает, когда картинки перестали приходить."""
    await asyncio.sleep(config.batch_quiet_seconds)

    async with _lock:
        batch = _batches.pop(chat_id, None)
    if batch is None or not (batch.added or batch.errors):
        return

    project = load_project(batch.slug)
    if project is None:
        await message.answer("Проект куда-то делся, пока я принимал картинки.")
        return

    lines: list[str] = []
    if batch.added:
        numbers = ", ".join(str(n) for n in batch.added)
        lines.append(f"Принял картинок: {len(batch.added)} (номера {numbers}).")
        lines.append(f"Всего в проекте: {len(project.images)}.")
    if batch.narrow:
        lines.append(
            "⚠ Узкие картинки, я их растянул: "
            + ", ".join(str(n) for n in batch.narrow)
            + f".\nЭто подпорка — при зуме будет мылить. Лучше найди оригиналы шире {config.min_image_width} px."
        )
    if batch.photos:
        lines.append(
            "⚠ Пришло сжатым фото: "
            + ", ".join(str(n) for n in batch.photos)
            + ".\nTelegram испортил качество. Лучше пришли эти же картинки файлом."
        )
    if batch.errors:
        lines.append("Не смог принять:\n" + "\n".join(batch.errors))

    await message.answer("\n\n".join(lines))
    log.info(
        "Пачка закончена: принято %s, ошибок %s, заняло %.1f с",
        len(batch.added), len(batch.errors), time.monotonic() - batch.started,
    )

    if batch.added:
        await send_contact_sheets(message, project)


async def _touch_batch(message: Message, project: Project) -> Batch:
    """Создаёт или продлевает пачку: таймер отсчитывается от последней картинки."""
    async with _lock:
        batch = _batches.get(message.chat.id)
        if batch is None or batch.slug != project.slug:
            batch = Batch(chat_id=message.chat.id, slug=project.slug)
            _batches[message.chat.id] = batch
        if batch.timer and not batch.timer.done():
            batch.timer.cancel()
        batch.timer = asyncio.create_task(_finish_batch(message, message.chat.id))
        return batch


async def _do_replace(message: Message, project: Project, number: int, file_id: str,
                      file_name: str, from_photo: bool) -> None:
    """Меняем картинку №N на новую. Озвучку не трогаем."""
    project.ensure_dirs()
    tmp = project.tmp_dir / f"replace_{number}_{int(time.time())}_{file_name or 'image.jpg'}"
    try:
        await message.bot.download(file_id, destination=tmp)
        result = await replace_image(project, number, tmp, orig_name=file_name,
                                     from_photo=from_photo)
    except Exception as exc:  # noqa: BLE001
        log.exception("Замена картинки №%s не удалась", number)
        tmp.unlink(missing_ok=True)
        await message.answer(f"Не смог заменить картинку №{number}: {exc}")
        return

    _set_pending_replace(None)

    segments = project.data.get("segments") or []
    used = sum(1 for item in segments if int(item.get("image", 0)) == number)

    lines = [f"Картинка №{number} заменена ({result.record['width']}×{result.record['height']})."]
    if used:
        lines.append(
            f"В сценарии она встречается {used} раз(а) — столько клипов пересчитаю."
        )
        lines.append("Запусти /render, остальное трогать не буду.")
    else:
        lines.append("В сценарии она пока не используется.")
    for warning in result.warnings:
        lines.append("⚠ " + warning)

    await message.answer("\n".join(lines))


async def _accept(message: Message, file_id: str, file_name: str, from_photo: bool,
                  file_size: int | None) -> None:
    project = get_active_project()
    if project is None:
        await message.answer(
            "Сначала создай проект: <code>/new название</code> — и присылай картинки в него."
        )
        return

    number = _pending_replace()
    if number is not None:
        await _do_replace(message, project, number, file_id, file_name, from_photo)
        return

    batch = await _touch_batch(message, project)

    if file_size and file_size > MAX_DOWNLOAD_BYTES:
        batch.errors.append(f"• {file_name}: больше 20 МБ, Telegram не отдаёт такие файлы боту")
        log.warning("Файл %s слишком большой (%s байт)", file_name, file_size)
        return

    project.ensure_dirs()
    tmp_path = project.tmp_dir / f"in_{int(time.time() * 1000)}_{file_name or 'image.jpg'}"
    try:
        await message.bot.download(file_id, destination=tmp_path)
    except Exception as exc:  # noqa: BLE001
        log.exception("Не смог скачать файл %s", file_name)
        batch.errors.append(f"• {file_name}: не смог скачать ({exc})")
        return

    try:
        result = await add_image(project, tmp_path, orig_name=file_name, from_photo=from_photo)
    except Exception as exc:  # noqa: BLE001
        log.exception("Не смог принять картинку %s", file_name)
        tmp_path.unlink(missing_ok=True)
        batch.errors.append(f"• {file_name}: {exc}")
        return

    number = result.record["n"]
    batch.added.append(number)
    if result.record.get("upscaled"):
        batch.narrow.append(number)
    if from_photo:
        batch.photos.append(number)


@router.message(F.document)
async def on_document(message: Message) -> None:
    doc = message.document
    if not _looks_like_image(doc.file_name or "", doc.mime_type):
        await message.answer(
            f"Файл «{doc.file_name}» не похож на картинку. "
            "Жду jpg, png или webp."
        )
        return
    await _accept(
        message,
        file_id=doc.file_id,
        file_name=doc.file_name or "image.jpg",
        from_photo=False,
        file_size=doc.file_size,
    )


@router.message(F.photo)
async def on_photo(message: Message) -> None:
    photo = message.photo[-1]  # самый крупный размер из присланных
    await _accept(
        message,
        file_id=photo.file_id,
        file_name="photo.jpg",
        from_photo=True,
        file_size=photo.file_size,
    )


@router.message(Command("replace"))
async def cmd_replace(message: Message, command: CommandObject) -> None:
    """Заменить картинку с номером N на новую."""
    project = get_active_project()
    if project is None:
        await message.answer("Сначала открой проект: /projects")
        return

    arg = (command.args or "").strip()
    if arg.lower() in ("отмена", "cancel", "стоп"):
        _set_pending_replace(None)
        await message.answer("Замену отменил.")
        return

    if not arg.isdigit():
        await message.answer(
            "Напиши номер картинки: <code>/replace 7</code>\n"
            "Потом пришли новую картинку файлом."
        )
        return

    number = int(arg)
    if project.image_by_number(number) is None:
        await message.answer(f"Картинки №{number} в проекте нет. Посмотреть номера: /images")
        return

    segments = project.data.get("segments") or []
    used = sum(1 for item in segments if int(item.get("image", 0)) == number)

    _set_pending_replace(number)
    text = [f"Жду новую картинку вместо №{number}. Пришли её файлом."]
    if used:
        text.append(f"После замены пересчитаю {used} клип(ов), где она стоит. Озвучку не трогаю.")
    text.append("Передумал — напиши <code>/replace отмена</code>")
    await message.answer("\n".join(text))
