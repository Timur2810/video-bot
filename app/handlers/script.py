"""Приём сценария: текстом или .txt файлом, разбор маркеров [N]."""

from __future__ import annotations

import time

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.handlers.common import require_project
from app.logs import get_logger
from app.projects import Project, get_active_project, now_iso
from app.script import MARKER_RE, format_preview, merge_segments, parse_script
from app.storage import read_json, write_json_atomic
from app.config import config

log = get_logger("сценарий")
router = Router(name="сценарий")

MAX_TEXT_BYTES = 500_000


def _waiting() -> bool:
    state = read_json(config.state_file, default={}) or {}
    return bool(state.get("waiting_script"))


def _set_waiting(value: bool) -> None:
    state = read_json(config.state_file, default={}) or {}
    state["waiting_script"] = value
    write_json_atomic(config.state_file, state)


def has_marker(text: str) -> bool:
    return any(MARKER_RE.match(line) for line in text.splitlines())


async def apply_script(message: Message, project: Project, raw: str) -> None:
    """Разбирает сценарий и, если всё чисто, сохраняет его в проект."""
    numbers = [item["n"] for item in project.images]
    if not numbers:
        await message.answer(
            "Сначала пришли картинки — иначе я не смогу проверить маркеры."
        )
        return

    result = parse_script(raw, numbers)

    if result.errors:
        text = "Сценарий не принят.\n\n" + "\n\n".join(result.errors)
        text += "\n\nПоправь и пришли заново — старый сценарий я не трогал."
        await message.answer(text)
        return

    old_segments = project.data.get("segments") or []
    merged = merge_segments(old_segments, result.segments)
    kept = sum(1 for item in merged if item.get("audio"))

    project.data["script"] = {"raw": raw, "updated_at": now_iso()}
    project.data["segments"] = merged
    project.save()
    _set_waiting(False)

    total_chars = sum(len(segment.text) for segment in result.segments)
    lines = [
        "Сценарий принят.",
        f"Кусков текста: {len(result.segments)}",
        f"Картинок используется: {len(result.used_images)} из {len(numbers)}",
        f"Знаков всего: {total_chars}",
    ]
    if kept:
        lines.append(f"Готовая озвучка сохранилась для кусков: {kept}")
    if result.warnings:
        lines.append("")
        lines.extend("⚠ " + warning for warning in result.warnings)
    lines.append("")
    lines.append("Начало сценария:")
    lines.append(format_preview(result.segments, limit=8))

    await message.answer("\n".join(lines))
    log.info(
        "Проект «%s»: сценарий сохранён, кусков %s, знаков %s",
        project.title, len(result.segments), total_chars,
    )


@router.message(Command("text"))
async def cmd_text(message: Message, command: CommandObject) -> None:
    project = await require_project(message)
    if project is None:
        return

    raw = (command.args or "").strip()
    if raw:
        await apply_script(message, project, raw)
        return

    _set_waiting(True)
    await message.answer(
        "Жду сценарий. Пришли его текстом или файлом .txt\n\n"
        "Маркеры картинок — на отдельных строках:\n"
        "<code>[7]\nЗевс родился на Крите…\n\n[12]\nЕго мать Рея…</code>\n\n"
        "Одна картинка может встречаться несколько раз — это нормально.\n"
        "Длинный сценарий лучше слать файлом: в одно сообщение Телеграм пускает "
        "только 4000 знаков."
    )


@router.message(Command("script"))
async def cmd_script(message: Message) -> None:
    project = await require_project(message)
    if project is None:
        return

    segments = project.data.get("segments") or []
    if not segments:
        await message.answer(
            "Сценария ещё нет. Пришли его командой /text или просто текстом с маркерами."
        )
        return

    numbers = [item["n"] for item in project.images]
    raw = (project.data.get("script") or {}).get("raw", "")
    result = parse_script(raw, numbers)

    lines = [
        f"<b>{project.title}</b> — сценарий",
        f"Кусков текста: {len(segments)}",
        f"Знаков: {sum(item.get('chars', 0) for item in segments)}",
    ]
    if result.errors:
        lines.append("")
        lines.append("⚠ Сейчас сценарий не сходится с картинками:")
        lines.extend(result.errors)
    elif result.warnings:
        lines.append("")
        lines.extend("⚠ " + warning for warning in result.warnings)

    lines.append("")
    lines.append(format_preview(result.segments or [], limit=10))
    await message.answer("\n".join(lines))


def is_text_file(message: Message) -> bool:
    doc = message.document
    if doc is None:
        return False
    name = (doc.file_name or "").lower()
    mime = doc.mime_type or ""
    return name.endswith(".txt") or mime.startswith("text/")


@router.message(F.document, is_text_file)
async def on_txt_file(message: Message) -> None:
    project = await require_project(message)
    if project is None:
        return

    doc = message.document
    if doc.file_size and doc.file_size > MAX_TEXT_BYTES:
        await message.answer("Файл со сценарием слишком большой, я такого не жду.")
        return

    project.ensure_dirs()
    tmp = project.tmp_dir / f"script_{int(time.time())}.txt"
    try:
        await message.bot.download(doc.file_id, destination=tmp)
        raw = tmp.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        log.exception("Не смог прочитать файл сценария")
        await message.answer(f"Не смог прочитать файл: {exc}")
        return
    finally:
        tmp.unlink(missing_ok=True)

    await apply_script(message, project, raw)


@router.message(F.text & ~F.text.startswith("/"))
async def on_plain_text(message: Message) -> None:
    text = message.text or ""

    if not has_marker(text) and not _waiting():
        await message.answer(
            "Не понял. Если это сценарий — в нём должны быть маркеры картинок "
            "в квадратных скобках на отдельной строке, например [7].\n"
            "Список команд: /help"
        )
        return

    project = get_active_project()
    if project is None:
        await message.answer(
            "Сначала создай проект: <code>/new название</code>"
        )
        return

    await apply_script(message, project, text)
