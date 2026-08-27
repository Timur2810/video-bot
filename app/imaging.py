"""Приём картинок: нумерация, проверка качества, апскейл."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageOps

from app.config import config
from app.ff import ffmpeg_available, upscale_image
from app.logs import get_logger
from app.projects import Project, now_iso
from app.storage import file_sha256

log = get_logger("картинки")

ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
# Pillow иначе ругается на большие сканы
Image.MAX_IMAGE_PIXELS = None


@dataclass
class AddResult:
    record: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def normalize_ext(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext == ".jpe":
        ext = ".jpg"
    return ext if ext in ALLOWED_EXT else ".jpg"


def read_size(path: Path) -> Optional[tuple[int, int]]:
    try:
        with Image.open(path) as img:
            return img.size
    except Exception as exc:  # noqa: BLE001 — картинка может быть битой
        log.warning("Не смог прочитать картинку %s: %s", path.name, exc)
        return None


def _fix_orientation(path: Path) -> bool:
    """Разворачивает картинку по метке EXIF, если она лежит на боку."""
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            orientation = exif.get(274, 1) if exif else 1
            if orientation in (1, 0, None):
                return False
            fixed = ImageOps.exif_transpose(img)
            params: dict[str, Any] = {}
            if path.suffix.lower() in (".jpg", ".jpeg"):
                params = {"quality": 95, "subsampling": 0}
            if fixed.mode in ("RGBA", "P") and path.suffix.lower() in (".jpg", ".jpeg"):
                fixed = fixed.convert("RGB")
            fixed.save(path, **params)
            log.info("Картинка %s была повёрнута по метке EXIF", path.name)
            return True
    except Exception as exc:  # noqa: BLE001
        log.warning("Не смог поправить поворот %s: %s", path.name, exc)
    return False


async def add_image(
    project: Project,
    src: Path,
    orig_name: str = "",
    from_photo: bool = False,
) -> AddResult:
    """Кладёт картинку в проект под следующим номером.

    Возвращает запись манифеста и список предупреждений для пользователя.
    """
    project.ensure_dirs()
    warnings: list[str] = []

    number = project.next_image_number()
    ext = normalize_ext(orig_name or src.name)
    dest = project.images_dir / f"{number:02d}{ext}"

    shutil.move(str(src), str(dest))
    _fix_orientation(dest)

    size = read_size(dest)
    if size is None:
        dest.unlink(missing_ok=True)
        raise ValueError("Файл не похож на картинку — не смог его открыть")

    width, height = size
    orig_width, orig_height = width, height
    upscaled = False

    if width < config.min_image_width:
        if ffmpeg_available():
            target = config.min_image_width
            tmp = project.tmp_dir / f"upscale_{dest.name}"
            try:
                await upscale_image(dest, tmp, target)
                shutil.move(str(tmp), str(dest))
                new_size = read_size(dest) or (target, height)
                width, height = new_size
                upscaled = True
                warnings.append(
                    f"Картинка была узкая ({orig_width} px), я растянул её до {width} px. "
                    f"Это подпорка: при зуме будет мылить. Лучше найди оригинал шире {config.min_image_width} px."
                )
            except Exception as exc:  # noqa: BLE001
                log.error("Апскейл %s не удался: %s", dest.name, exc)
                warnings.append(
                    f"Картинка узкая ({orig_width} px), но растянуть её не вышло. "
                    "Качество при зуме будет плохое."
                )
                tmp.unlink(missing_ok=True)
        else:
            warnings.append(
                f"Картинка узкая ({orig_width} px), нужен ffmpeg чтобы её растянуть, а его нет на сервере."
            )

    if from_photo:
        warnings.append(
            "Это сжатое фото, Telegram уже испортил качество. "
            "Пришли ту же картинку файлом (скрепка → Файл), будет заметно лучше."
        )

    record = {
        "n": number,
        "file": dest.name,
        "orig_name": orig_name or src.name,
        "width": width,
        "height": height,
        "orig_width": orig_width,
        "orig_height": orig_height,
        "upscaled": upscaled,
        "from_photo": from_photo,
        "sha256": file_sha256(dest),
        "added_at": now_iso(),
    }
    project.images.append(record)
    project.save()

    log.info(
        "Проект «%s»: добавлена картинка №%s (%s, %s×%s%s)",
        project.title, number, dest.name, width, height,
        ", растянута" if upscaled else "",
    )
    return AddResult(record=record, warnings=warnings)


async def replace_image(project: Project, number: int, src: Path, orig_name: str = "",
                        from_photo: bool = False) -> AddResult:
    """Заменяет картинку с номером N новым файлом (для /replace)."""
    old = project.image_by_number(number)
    if old is None:
        raise ValueError(f"Картинки №{number} в проекте нет")

    project.ensure_dirs()
    warnings: list[str] = []
    ext = normalize_ext(orig_name or src.name)
    dest = project.images_dir / f"{number:02d}{ext}"

    for candidate in project.images_dir.glob(f"{number:02d}.*"):
        candidate.unlink(missing_ok=True)

    shutil.move(str(src), str(dest))
    _fix_orientation(dest)

    size = read_size(dest)
    if size is None:
        raise ValueError("Файл не похож на картинку — не смог его открыть")
    width, height = size
    orig_width, orig_height = width, height
    upscaled = False

    if width < config.min_image_width and ffmpeg_available():
        tmp = project.tmp_dir / f"upscale_{dest.name}"
        try:
            await upscale_image(dest, tmp, config.min_image_width)
            shutil.move(str(tmp), str(dest))
            width, height = read_size(dest) or (config.min_image_width, height)
            upscaled = True
            warnings.append(
                f"Картинка была узкая ({orig_width} px), растянул до {width} px. Лучше найти оригинал побольше."
            )
        except Exception as exc:  # noqa: BLE001
            log.error("Апскейл %s не удался: %s", dest.name, exc)
            tmp.unlink(missing_ok=True)
    elif width < config.min_image_width:
        warnings.append(f"Картинка узкая ({orig_width} px), качество при зуме пострадает.")

    if from_photo:
        warnings.append("Это сжатое фото. Пришли файлом — будет лучше.")

    old.update({
        "file": dest.name,
        "orig_name": orig_name or src.name,
        "width": width,
        "height": height,
        "orig_width": orig_width,
        "orig_height": orig_height,
        "upscaled": upscaled,
        "from_photo": from_photo,
        "sha256": file_sha256(dest),
        "added_at": now_iso(),
    })
    project.save()
    log.info("Проект «%s»: картинка №%s заменена", project.title, number)
    return AddResult(record=old, warnings=warnings)
