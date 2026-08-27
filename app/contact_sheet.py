"""Контрольный лист: коллаж из картинок проекта с крупными номерами."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageFont

from app.config import config
from app.logs import get_logger
from app.projects import Project

log = get_logger("контр.лист")

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]

CELL_W = 480
CELL_H = 270
PAD = 10
HEADER_H = 64
BG = (24, 24, 28)
CELL_BG = (12, 12, 14)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    log.warning("Не нашёл жирный шрифт, номера будут мелкие")
    return ImageFont.load_default()


def _columns(count: int) -> int:
    if count <= 2:
        return count or 1
    if count <= 4:
        return 2
    if count <= 9:
        return 3
    return 4


def _thumb(path: Path, box_w: int, box_h: int) -> Image.Image:
    cell = Image.new("RGB", (box_w, box_h), CELL_BG)
    try:
        with Image.open(path) as img:
            img = img.convert("RGB")
            img.thumbnail((box_w, box_h), Image.LANCZOS)
            cell.paste(img, ((box_w - img.width) // 2, (box_h - img.height) // 2))
    except Exception as exc:  # noqa: BLE001
        log.error("Не смог открыть %s для листа: %s", path, exc)
        draw = ImageDraw.Draw(cell)
        draw.text((box_w // 2 - 40, box_h // 2 - 10), "нет файла", font=_font(22), fill=(220, 80, 80))
    return cell


def _draw_number(canvas: Image.Image, x: int, y: int, number: int) -> None:
    """Крупный номер в углу ячейки: жёлтый, с чёрной обводкой."""
    draw = ImageDraw.Draw(canvas)
    font = _font(int(CELL_H * 0.36))
    text = str(number)
    box = draw.textbbox((0, 0), text, font=font, stroke_width=6)
    tw, th = box[2] - box[0], box[3] - box[1]
    pad = 10
    draw.rectangle(
        [x, y, x + tw + pad * 2, y + th + pad * 2],
        fill=(0, 0, 0),
    )
    draw.text(
        (x + pad - box[0], y + pad - box[1]),
        text,
        font=font,
        fill=(255, 214, 10),
        stroke_width=6,
        stroke_fill=(0, 0, 0),
    )


def build_sheet(items: Sequence[tuple[int, Path]], out_path: Path, header: str) -> Path:
    """Собирает один лист из переданных (номер, путь)."""
    cols = _columns(len(items))
    rows = (len(items) + cols - 1) // cols
    width = cols * CELL_W + PAD * (cols + 1)
    height = HEADER_H + rows * CELL_H + PAD * (rows + 1)

    canvas = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(canvas)
    draw.text((PAD + 6, 18), header, font=_font(30), fill=(235, 235, 235))

    for index, (number, path) in enumerate(items):
        col = index % cols
        row = index // cols
        x = PAD + col * (CELL_W + PAD)
        y = HEADER_H + PAD + row * (CELL_H + PAD)
        canvas.paste(_thumb(path, CELL_W, CELL_H), (x, y))
        draw.rectangle([x, y, x + CELL_W - 1, y + CELL_H - 1], outline=(70, 70, 76), width=2)
        _draw_number(canvas, x + 6, y + 6, number)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=88, optimize=True)
    log.info("Контрольный лист готов: %s (%s картинок)", out_path.name, len(items))
    return out_path


def build_sheets(project: Project) -> list[Path]:
    """Собирает один или несколько листов для всех картинок проекта."""
    items: list[tuple[int, Path]] = []
    for record in sorted(project.images, key=lambda r: r["n"]):
        items.append((record["n"], project.images_dir / record["file"]))

    if not items:
        return []

    per_sheet = max(1, config.sheet_max_items)
    chunks = [items[i:i + per_sheet] for i in range(0, len(items), per_sheet)]
    project.tmp_dir.mkdir(parents=True, exist_ok=True)

    out: list[Path] = []
    for index, chunk in enumerate(chunks, start=1):
        if len(chunks) == 1:
            header = f"{project.title} — картинок {len(items)}"
        else:
            header = f"{project.title} — лист {index} из {len(chunks)} (всего {len(items)})"
        path = project.tmp_dir / f"sheet_{index}.jpg"
        out.append(build_sheet(chunk, path, header))
    return out
