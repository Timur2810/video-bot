#!/usr/bin/env python3
"""Проверка этапа 1 без Telegram.

Делает всё то же, что бот: создаёт проект, принимает картинки, нумерует их,
ловит узкие, собирает контрольный лист. Полезно, когда сервера ещё нет
или когда что-то сломалось и надо понять, бот виноват или код.

Запуск:  python3 tools/selfcheck.py
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

from app.config import config  # noqa: E402
from app.contact_sheet import build_sheets  # noqa: E402
from app.imaging import add_image  # noqa: E402
from app.projects import create_project, find_project, delete_project  # noqa: E402
from app.script import parse_script  # noqa: E402
from app.handlers.plan import format_plan  # noqa: E402
from app.progress import human_time  # noqa: E402
from app.timeline import build_timeline, total_seconds  # noqa: E402
from app.voice import synthesize_project  # noqa: E402
from app.ff import ffmpeg_available  # noqa: E402
from app.publish import publish  # noqa: E402
from app.render.assemble import build_audio_track, render_pass_b  # noqa: E402
from app.render.clips import build_clip_plans, pending_clips, render_pass_a  # noqa: E402
from app.render.plan import build_frame_plan, check_plan  # noqa: E402
from app.render.subs import build_ass  # noqa: E402

PROJECT_NAME = "проверка"
COLORS = [
    (196, 62, 62), (62, 120, 196), (74, 158, 92), (198, 148, 48),
    (140, 84, 178), (54, 160, 168), (188, 96, 140), (96, 96, 108),
]
# ширина, высота — специально разные пропорции, последняя нарочно узкая
SIZES = [
    (3200, 1800), (2400, 1350), (2560, 1440), (2200, 2200),
    (2400, 3000), (3000, 1200), (2560, 1440), (1280, 720),
]


def make_test_image(path: Path, index: int, size: tuple[int, int]) -> None:
    color = COLORS[index % len(COLORS)]
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, size[0] - 40, size[1] - 40], outline=(255, 255, 255), width=12)
    step = max(size) // 12
    for x in range(0, size[0] + size[1], step):
        draw.line([(x, 0), (x - size[1], size[1])], fill=(255, 255, 255, 60), width=3)
    img.save(path, "JPEG", quality=92)


async def render_check(project) -> None:
    """Этапы 5–8: зум, сборка, субтитры, ссылка."""
    print("\n--- Этапы 5–8: рендер ---")
    if not ffmpeg_available():
        print("  ffmpeg не найден — рендер пропускаю. Поставь: sudo apt install ffmpeg")
        return

    slots = build_timeline(project)
    frames = build_frame_plan(slots)
    problems = check_plan(frames)
    print(f"  арифметика: {problems or 'сходится'}")
    assert not problems, "арифметика склейки не сходится"

    plans = build_clip_plans(project, slots, frames.clip)
    print(f"  клипов: {len(plans)}, кадров всего: {frames.total} ({frames.total_seconds:.2f} с)")

    async def show(done: int, total: int) -> None:
        print(f"    зум: {done} из {total}")

    await render_pass_a(project, plans, progress=show)
    assert not pending_clips(project, plans), "не все клипы посчитались"

    again = await render_pass_a(project, plans)
    print(f"  повторный проход А: пересчитано {0 if again == 0 else 1} клипов (должно быть 0)")

    track = await build_audio_track(project, slots)
    subs = build_ass(slots, project.render_dir / "subs.ass")
    video, duration, got = await render_pass_b(project, plans, frames, track, subtitles=subs)
    print(f"  видео: {duration:.3f} с, кадров {got}, ждали {frames.total}")
    assert abs(got - frames.total) <= 1, "длина видео не сошлась со звуком"

    published = publish(project, video)
    print(f"  выложено: {published.url} ({published.human})")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Проверка бота без Telegram")
    parser.add_argument("--render", action="store_true",
                        help="ещё и собрать тестовое видео (дольше)")
    args = parser.parse_args()

    print(f"Папка с данными: {config.data_dir}")

    old = find_project(PROJECT_NAME)
    if old:
        print("Старый тестовый проект найден — удаляю")
        delete_project(old)

    project = create_project(PROJECT_NAME)
    print(f"Создан проект «{project.title}» → {project.dir}")

    source = project.tmp_dir / "source"
    source.mkdir(parents=True, exist_ok=True)

    for index, size in enumerate(SIZES):
        src = source / f"test_{index}.jpg"
        make_test_image(src, index, size)
        result = await add_image(project, src, orig_name=src.name)
        rec = result.record
        note = ""
        if result.warnings:
            note = "  ⚠ " + " | ".join(w.split(".")[0] for w in result.warnings)
        print(f"  №{rec['n']:>2}  {rec['file']:<8} {rec['orig_width']}×{rec['orig_height']}{note}")

    print("\nПеречитываю манифест с диска (проверка, что состояние переживёт перезапуск)…")
    again = find_project(PROJECT_NAME)
    assert again is not None, "проект не читается с диска"
    assert len(again.images) == len(SIZES), "в манифесте не все картинки"
    print(f"  в project.json картинок: {len(again.images)} — совпало")

    sheets = build_sheets(again)
    print("\nКонтрольный лист:")
    for sheet in sheets:
        print(f"  {sheet}  ({sheet.stat().st_size // 1024} КБ)")

    print("\n--- Этап 2: разбор сценария ---")
    good = "\n".join([
        "[3]", "Zeus was born on Crete, in a cave on Mount Ida.", "",
        "[1]", "His mother Rhea tricked Cronus with a stone.", "",
        "[3]", "And Zeus grew up far from his father.",
    ])
    result = parse_script(good, [item["n"] for item in again.images])
    print(f"  кусков текста: {len(result.segments)}, ошибок: {len(result.errors)}")
    for warning in result.warnings:
        print(f"  ⚠ {warning}")
    assert result.ok, "нормальный сценарий не разобрался"

    print("  проверяю, что ошибки ловятся:")
    broken = parse_script("Текст без маркера\n[99]\nещё текст", [1, 2, 3])
    for error in broken.errors:
        print("    • " + error.splitlines()[0])
    assert broken.errors, "битый сценарий прошёл проверку"

    print("\n--- Этапы 3 и 4: озвучка и сухой прогон ---")
    print("  (проверочный движок «stub»: тишина нужной длины, нейросети не нужны)")
    again.data["script"] = {"raw": good, "updated_at": None}
    again.data["segments"] = [segment.to_dict() for segment in result.segments]
    again.save()

    voice = await synthesize_project(again, provider_name="stub")
    if not voice.ok:
        print(f"  ОШИБКА: {voice.error}")
        raise SystemExit(1)
    print(f"  озвучено заново: {voice.fresh}, из кэша: {voice.from_cache}")

    voice2 = await synthesize_project(again, provider_name="stub")
    print(f"  повторный запуск — заново {voice2.fresh} (должно быть 0), было готово {voice2.reused}")
    assert voice2.fresh == 0, "кэш или возобновление не работают"

    slots = build_timeline(again)
    print("\n  План:")
    for row in format_plan(slots):
        print("    " + row)
    print(f"    Итого: {human_time(total_seconds(slots))}, кусков {len(slots)}")

    if args.render:
        await render_check(again)

    shutil.rmtree(source, ignore_errors=True)
    print("\nВсё сошлось. Открой файл контрольного листа и проверь, что номера видно.")


if __name__ == "__main__":
    asyncio.run(main())
