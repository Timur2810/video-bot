"""Команды про проекты: /start, /help, /new, /projects, /open, /status, /images, /delete."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import FSInputFile, Message

from app.contact_sheet import build_sheets
from app.logs import get_logger
from app.projects import (
    Project,
    create_project,
    delete_project,
    find_project,
    get_active_project,
    list_projects,
    set_active_slug,
)

log = get_logger("команды")
router = Router(name="команды")

HELP = (
    "<b>Что я умею сейчас</b>\n\n"
    "/new название — создать проект\n"
    "/projects — список проектов\n"
    "/open название — переключиться на проект\n"
    "/status — что сейчас в проекте\n"
    "/images — прислать контрольный лист картинок\n"
    "/delete название — удалить проект\n\n"
    "<b>Картинки</b>\n"
    "Присылай их файлом (скрепка → Файл), можно пачкой. "
    "Порядок и имена не важны — я нумерую по порядку получения. "
    "Когда пачка закончится, пришлю контрольный лист с номерами."
)

NO_PROJECT = (
    "Сейчас нет открытого проекта.\n"
    "Создай новый: <code>/new название</code>\n"
    "или открой старый: <code>/open название</code>"
)


async def require_project(message: Message) -> Project | None:
    project = get_active_project()
    if project is None:
        await message.answer(NO_PROJECT)
        return None
    return project


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    project = get_active_project()
    hello = "Привет. Я собираю видео из картинок и сценария.\n\n" + HELP
    if project:
        hello += f"\n\nОткрыт проект: <b>{project.title}</b>"
    await message.answer(hello)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP)


@router.message(Command("new"))
async def cmd_new(message: Message, command: CommandObject) -> None:
    name = (command.args or "").strip()
    if not name:
        await message.answer("Напиши название: <code>/new греция</code>")
        return
    try:
        project = create_project(name)
    except FileExistsError:
        await message.answer(
            f"Проект с таким названием уже есть. Открыть его: <code>/open {name}</code>"
        )
        return
    except ValueError as exc:
        await message.answer(f"Не могу создать проект: {exc}")
        return

    set_active_slug(project.slug)
    await message.answer(
        f"Готово. Создал проект <b>{project.title}</b> и открыл его.\n\n"
        "Теперь присылай картинки файлами (скрепка → Файл). Можно пачкой."
    )


@router.message(Command("projects"))
async def cmd_projects(message: Message) -> None:
    projects = list_projects()
    if not projects:
        await message.answer("Проектов пока нет. Создай первый: <code>/new название</code>")
        return

    active = get_active_project()
    lines = ["<b>Проекты</b>", ""]
    for project in projects:
        mark = "▶️ " if active and project.slug == active.slug else "• "
        images = len(project.images)
        lines.append(f"{mark}<b>{project.title}</b> — картинок {images}")
    lines.append("")
    lines.append("Переключиться: <code>/open название</code>")
    await message.answer("\n".join(lines))


@router.message(Command("open"))
async def cmd_open(message: Message, command: CommandObject) -> None:
    name = (command.args or "").strip()
    if not name:
        await message.answer("Напиши название: <code>/open греция</code>")
        return
    project = find_project(name)
    if project is None:
        await message.answer(
            f"Проекта «{name}» не нашёл. Посмотри список: /projects"
        )
        return
    set_active_slug(project.slug)
    await message.answer(
        f"Открыл проект <b>{project.title}</b>. Картинок в нём: {len(project.images)}."
    )


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    project = await require_project(message)
    if project is None:
        return

    images = project.images
    narrow = [str(item["n"]) for item in images if item.get("upscaled")]
    from_photo = [str(item["n"]) for item in images if item.get("from_photo")]

    lines = [
        f"<b>{project.title}</b>",
        f"Картинок: {len(images)}",
    ]
    if narrow:
        lines.append("Растянутые (были узкие): " + ", ".join(narrow))
    if from_photo:
        lines.append("Пришли сжатым фото: " + ", ".join(from_photo))
    script = (project.data.get("script") or {}).get("raw") or ""
    lines.append("Сценарий: " + ("загружен" if script.strip() else "ещё нет"))
    await message.answer("\n".join(lines))


@router.message(Command("images"))
async def cmd_images(message: Message) -> None:
    project = await require_project(message)
    if project is None:
        return
    await send_contact_sheets(message, project)


@router.message(Command("delete"))
async def cmd_delete(message: Message, command: CommandObject) -> None:
    args = (command.args or "").strip()
    if not args:
        await message.answer("Напиши название: <code>/delete греция</code>")
        return

    confirm = False
    name = args
    if args.lower().endswith(" да"):
        name = args[:-3].strip()
        confirm = True

    project = find_project(name)
    if project is None:
        await message.answer(f"Проекта «{name}» не нашёл.")
        return

    if not confirm:
        await message.answer(
            f"Удалить проект <b>{project.title}</b> вместе с картинками и видео?\n"
            f"Если да, пришли: <code>/delete {name} да</code>"
        )
        return

    delete_project(project)
    await message.answer(f"Проект <b>{project.title}</b> удалён.")


async def send_contact_sheets(message: Message, project: Project) -> None:
    """Строит и отправляет контрольный лист (или несколько листов)."""
    if not project.images:
        await message.answer("В проекте ещё нет картинок. Пришли их файлами.")
        return

    await message.bot.send_chat_action(message.chat.id, "upload_photo")
    try:
        sheets = build_sheets(project)
    except Exception as exc:  # noqa: BLE001
        log.exception("Не смог собрать контрольный лист")
        await message.answer(f"Не смог собрать контрольный лист: {exc}")
        return

    for index, sheet in enumerate(sheets, start=1):
        caption = None
        if index == len(sheets):
            caption = (
                f"Контрольный лист: {len(project.images)} картинок.\n"
                "Номера на картинках — это те самые номера для маркеров в сценарии."
            )
        await message.answer_photo(FSInputFile(sheet), caption=caption)
