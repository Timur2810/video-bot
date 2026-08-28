"""Рендер: проход А (зум), подтверждение по времени, проход Б (сборка), ссылка."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.config import config
from app.handlers.common import require_project
from app.handlers.plan import check_script
from app.logs import get_logger
from app.progress import Progress, human_minutes, human_time
from app.projects import Project, apply_settings, get_active_project
from app.publish import publish
from app.render.assemble import build_audio_track, render_pass_b
from app.render.clips import (
    ClipPlan,
    clip_direction,
    build_clip_plans,
    cleanup_extra_clips,
    pending_clips,
    remember_clip,
    render_clip,
    render_pass_a,
)
from app.render.plan import FramePlan, build_frame_plan, check_plan
from app.render.subs import build_ass
from app.storage import human_size
from app.timeline import Slot, build_timeline
from app.voice import all_ready

log = get_logger("рендер")
router = Router(name="рендер")

# столько клипов досчитываем без вопросов — это быстро
SMALL_BATCH = 3
# дольше этого рендер считается долгим, и я предлагаю ускориться
LONG_RENDER_SECONDS = 40 * 60
# примерно во столько раз сборка быстрее зума
PASS_B_SHARE = 0.25
TELEGRAM_LIMIT = 48 * 1024 * 1024

# Рендерим строго по одному: два ffmpeg на двух ядрах не ускоряют работу,
# а только мешают друг другу. Остальные ждут очереди и стартуют сами.
_render_lock = asyncio.Lock()
_queued: set[str] = set()
_current: str = ""


@asynccontextmanager
async def render_slot(message: Message, project: Project):
    """Занимает единственное место под рендер, остальных ставит в очередь."""
    global _current

    if _render_lock.locked():
        await message.answer(
            f"Сейчас считается «{_current}». Поставил в очередь — "
            "начну сразу, как освободится."
        )

    async with _render_lock:
        _current = project.title
        try:
            yield
        finally:
            _current = ""


@dataclass
class Prepared:
    project: Project
    slots: list[Slot]
    frames: FramePlan
    plans: list[ClipPlan]


def keyboard(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=title, callback_data=data) for title, data in row]
            for row in rows
        ]
    )


async def prepare(message: Message, project: Project) -> Optional[Prepared]:
    """Общие проверки перед рендером."""
    errors = check_script(project)
    if errors:
        await message.answer("Так рендерить нельзя:\n\n" + "\n\n".join(errors))
        return None

    if not all_ready(project):
        await message.answer(
            "Сначала сделай сухой прогон: /plan\n"
            "Он озвучит текст и посчитает длительности — без этого рендерить нечего."
        )
        return None

    apply_settings(project)
    slots = build_timeline(project)
    frames = build_frame_plan(slots)

    problems = check_plan(frames)
    if problems:
        await message.answer(
            "Арифметика не сходится, рендерить не буду:\n\n" + "\n".join(problems)
        )
        log.error("План не прошёл проверку: %s", problems)
        return None

    for warning in frames.warnings:
        log.warning("Предупреждение плана: %s", warning)

    try:
        plans = build_clip_plans(project, slots, frames.clip)
    except ValueError as exc:
        await message.answer(str(exc))
        return None

    cleanup_extra_clips(project, plans)
    project.save()
    return Prepared(project=project, slots=slots, frames=frames, plans=plans)


@router.message(Command("render"))
async def cmd_render(message: Message) -> None:
    project = await require_project(message)
    if project is None:
        return
    await start_render(message, project)


async def start_render(message: Message, project: Project) -> None:
    if project.slug in _queued:
        await message.answer("Этот проект уже в работе или в очереди. Подожди.")
        return

    prepared = await prepare(message, project)
    if prepared is None:
        return

    _queued.add(project.slug)
    try:
        todo = pending_clips(project, prepared.plans)

        if not todo:
            await message.answer("Клипы уже посчитаны, перехожу к сборке.")
            await run_full_render(message, prepared, skip_pass_a=True)
            return

        if len(todo) <= SMALL_BATCH:
            await message.answer(
                f"Пересчитать нужно клипов: {len(todo)}. Это быстро, спрашивать не буду."
            )
            await run_full_render(message, prepared)
            return

        await measure_and_ask(message, prepared, todo)
    finally:
        _queued.discard(project.slug)


async def measure_and_ask(message: Message, prepared: Prepared, todo: list[ClipPlan]) -> None:
    """Считаем один клип, замеряем время и спрашиваем разрешения на остальное."""
    project = prepared.project
    probe = todo[0]

    note = await message.answer(
        f"Сначала посчитаю один клип и замерю время.\n"
        f"Клип {probe.index + 1}, картинка №{probe.image}, {probe.seconds:.0f} с."
    )

    try:
        async with render_slot(message, project):
            spent = await render_clip(probe)
            remember_clip(project, probe)
    except Exception as exc:  # noqa: BLE001
        log.exception("Пробный клип не посчитался")
        await note.edit_text(f"Пробный клип не посчитался:\n{exc}")
        return

    per_frame = spent / max(1, probe.frames)
    rest_frames = sum(plan.frames for plan in todo[1:])
    pass_a_left = per_frame * rest_frames
    pass_b = prepared.frames.total_seconds * PASS_B_SHARE
    estimate = pass_a_left + pass_b

    lines = [
        f"Клип {probe.seconds:.0f} секунд считался {human_minutes(spent)}.",
        f"Осталось клипов: {len(todo) - 1}.",
        f"Весь ролик ({human_time(prepared.frames.total_seconds)}) — "
        f"примерно {human_minutes(estimate)}.",
        "",
    ]

    if estimate > LONG_RENDER_SECONDS:
        lines.append("Это долго. Могу ускорить, но качество чуть просядет:")
        lines.append(f"• меньше апскейл ({config.zoom_prescale_width} → 4000) — примерно вдвое быстрее")
        lines.append(f"• {config.fps} кадров в секунду → 24 — примерно на пятую часть быстрее")
        lines.append("• быстрый пресет — заметно быстрее, файл крупнее")
        lines.append("")
        lines.append("Выбери вариант или гони как есть.")
        markup = keyboard([
            [("Гоним как есть", "r:go")],
            [("Апскейл 4000", "r:p4000"), ("24 кадра", "r:fps24")],
            [("Быстрый пресет", "r:fast")],
            [("Отмена", "r:cancel")],
        ])
    else:
        lines.append("Запускать?")
        markup = keyboard([[("Гоним", "r:go"), ("Отмена", "r:cancel")]])

    await note.edit_text("\n".join(lines), reply_markup=markup)
    log.info(
        "Замер: клип %.1f с за %.1f с → весь ролик примерно %.0f с",
        probe.seconds, spent, estimate,
    )


@router.callback_query(F.data.startswith("r:"))
async def on_render_button(callback: CallbackQuery) -> None:
    action = (callback.data or "").split(":", 1)[1]
    message = callback.message
    project = get_active_project()

    if project is None or message is None:
        await callback.answer("Проект потерялся")
        return

    if action == "cancel":
        await callback.answer("Отменил")
        await message.edit_text("Рендер отменён. Всё посчитанное сохранил.")
        return

    if action == "go":
        await callback.answer("Поехали")
        await message.edit_text("Запускаю рендер.")
        if project.slug in _queued:
            await message.answer("Этот проект уже в работе.")
            return
        prepared = await prepare(message, project)
        if prepared is None:
            return
        _queued.add(project.slug)
        try:
            await run_full_render(message, prepared)
        finally:
            _queued.discard(project.slug)
        return

    settings = project.data.setdefault("settings", {})
    if action == "p4000":
        settings["zoom_prescale_width"] = 4000
        told = "Уменьшил апскейл до 4000."
    elif action == "fps24":
        settings["fps"] = 24
        told = "Поставил 24 кадра в секунду."
    elif action == "fast":
        settings["render_preset_clip"] = "veryfast"
        told = "Поставил быстрый пресет."
    else:
        await callback.answer("Не понял кнопку")
        return

    project.save()
    apply_settings(project)
    await callback.answer(told)
    await message.edit_text(f"{told}\nПересчитываю замер с новыми настройками.")

    prepared = await prepare(message, project)
    if prepared is None:
        return
    todo = pending_clips(project, prepared.plans)
    if not todo:
        await run_full_render(message, prepared, skip_pass_a=True)
        return
    await measure_and_ask(message, prepared, todo)


async def run_full_render(message: Message, prepared: Prepared, skip_pass_a: bool = False) -> None:
    """Проход А по недостающим клипам, потом проход Б целиком."""
    project = prepared.project

    async with render_slot(message, project):
        if not skip_pass_a:
            todo = pending_clips(project, prepared.plans)
            if todo:
                progress = Progress(message, f"Зум по картинкам, клипов {len(todo)}")
                await progress.start("начинаю")

                async def on_clip(done: int, total: int) -> None:
                    await progress.update(done, total, "зум")

                try:
                    spent = await render_pass_a(project, prepared.plans, progress=on_clip, only=todo)
                except Exception as exc:  # noqa: BLE001
                    log.exception("Проход А упал")
                    await progress.finish("упал")
                    await message.answer(
                        f"Зум сломался:\n{exc}\n\n"
                        "Всё посчитанное сохранил — запусти /render ещё раз, продолжу с этого места."
                    )
                    return
                await progress.finish(f"готово за {human_minutes(spent)}")

        await assemble(message, prepared)


async def assemble(message: Message, prepared: Prepared) -> None:
    """Проход Б: звук, переходы, субтитры, проверка длины, ссылка."""
    project = prepared.project
    subs_on = bool((project.data.get("settings") or {}).get("subs", True))

    progress = Progress(message, "Сборка")
    await progress.start("склеиваю звук")

    try:
        track = await build_audio_track(project, prepared.slots)
    except Exception as exc:  # noqa: BLE001
        log.exception("Звуковая дорожка не собралась")
        await progress.finish("упала")
        await message.answer(f"Не смог склеить звук:\n{exc}")
        return

    subs_path: Optional[Path] = None
    if subs_on:
        await progress.finish("делаю субтитры")
        try:
            subs_path = build_ass(prepared.slots, project.render_dir / "subs.ass")
        except Exception as exc:  # noqa: BLE001
            log.exception("Субтитры не собрались")
            await message.answer(
                f"Субтитры не получились ({exc}). Соберу ролик без них."
            )
            subs_path = None

    await progress.finish("склеиваю видео, это несколько минут")

    try:
        video, duration, frames = await render_pass_b(
            project, prepared.plans, prepared.frames, track, subtitles=subs_path
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("Проход Б упал")
        await progress.finish("упал")
        await message.answer(f"Сборка сломалась:\n{exc}")
        return

    expected = prepared.frames.total
    if frames and abs(frames - expected) > 1:
        await progress.finish("собралось, но с ошибкой")
        await message.answer(
            "Собрал, но длина не сошлась, поэтому результат не отдаю.\n"
            f"Ожидал {expected} кадров ({human_time(expected / prepared.frames.fps)}), "
            f"получилось {frames} ({human_time(duration)}).\n"
            "Напиши мне об этом — надо разбираться."
        )
        log.error("Длина видео не сошлась: ждали %s кадров, вышло %s", expected, frames)
        return

    minutes = human_minutes(progress.elapsed)
    if progress.elapsed > 15 * 60:
        log.warning("Проход Б занял %s — это дольше обычного", minutes)
        await message.answer(
            f"Сборка заняла {minutes}, это дольше обычного. Обычно она укладывается "
            "в несколько минут — если так будет всегда, скажи мне."
        )

    await progress.finish(f"готово за {minutes}")

    try:
        published = publish(project, video)
    except Exception as exc:  # noqa: BLE001
        log.exception("Не смог выложить ролик")
        await message.answer(
            f"Ролик готов и лежит на сервере: <code>{video}</code>\n"
            f"Но выложить его не вышло: {exc}"
        )
        return

    lines = [
        "Готово.",
        f"Длина: {human_time(duration)} · размер: {published.human}",
        f"Субтитры: {'есть' if subs_on else 'нет'}",
        "",
        f"Скачать: {published.url}",
        f"Ссылка живёт {published.days} дней.",
    ]
    await message.answer("\n".join(lines), disable_web_page_preview=True)

    if published.size <= TELEGRAM_LIMIT:
        try:
            await message.answer_document(FSInputFile(video), caption="он же файлом")
        except Exception as exc:  # noqa: BLE001
            log.warning("Файлом не ушёл: %s", exc)

    log.info(
        "Проект «%s»: ролик готов, %.1f с, %s",
        project.title, duration, human_size(published.size),
    )


@router.message(Command("zoom"))
async def cmd_zoom(message: Message, command: CommandObject) -> None:
    """Как часто картинки шевелятся."""
    project = await require_project(message)
    if project is None:
        return

    apply_settings(project)
    arg = (command.args or "").strip().lower()
    settings = project.data.setdefault("settings", {})

    if not arg:
        await message.answer(
            f"{describe_zoom(config.zoom_every)}\n\n"
            "Поменять:\n"
            "<code>/zoom 3</code> — на каждой третьей (спокойно)\n"
            "<code>/zoom 2</code> — на каждой второй\n"
            "<code>/zoom 1</code> — на всех\n"
            "<code>/zoom off</code> — нигде, картинки стоят"
        )
        return

    if arg in ("off", "выкл", "нет", "0"):
        value = 0
    elif arg.isdigit():
        value = int(arg)
    else:
        await message.answer("Напиши число: <code>/zoom 3</code> или <code>/zoom off</code>")
        return

    if value > 20:
        await message.answer("Слишком редко. Разумный предел — 20.")
        return

    settings["zoom_every"] = value
    project.save()
    apply_settings(project)

    changed = count_changed_clips(project, value)
    lines = [describe_zoom(value) + "."]
    if changed:
        lines.append(f"Пересчитать придётся клипов: {changed}. Запусти /render.")
    else:
        lines.append("Пересчитывать нечего.")
    await message.answer("\n".join(lines))


def describe_zoom(every: int) -> str:
    if every <= 0:
        return "Зума нет, картинки стоят неподвижно"
    if every == 1:
        return "Зум на каждой картинке"
    return f"Зум на каждой {every}-й картинке, остальные стоят"


def count_changed_clips(project: Project, every: int) -> int:
    """Сколько клипов придётся пересчитать при таком шаге зума."""
    saved = {int(row["i"]): row.get("direction") for row in (project.data.get("clips") or [])}
    if not saved:
        return 0
    return sum(
        1 for index, direction in saved.items()
        if direction != clip_direction(index, every)
    )


@router.message(Command("subs"))
async def cmd_subs(message: Message, command: CommandObject) -> None:
    project = await require_project(message)
    if project is None:
        return

    arg = (command.args or "").strip().lower()
    settings = project.data.setdefault("settings", {})
    current = bool(settings.get("subs", True))

    if arg in ("on", "вкл", "да"):
        settings["subs"] = True
    elif arg in ("off", "выкл", "нет"):
        settings["subs"] = False
    else:
        await message.answer(
            f"Субтитры сейчас {'включены' if current else 'выключены'}.\n"
            "Поменять: <code>/subs on</code> или <code>/subs off</code>"
        )
        return

    project.save()
    await message.answer(
        f"Субтитры {'включены' if settings['subs'] else 'выключены'}.\n"
        "Пересобрать ролик: /render (зум пересчитывать не придётся)."
    )
