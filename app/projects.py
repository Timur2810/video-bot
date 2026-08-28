"""Проекты: папка + манифест project.json.

Всё состояние живёт на диске, поэтому перезапуск бота ничего не теряет.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.config import Config, config
from app.logs import get_logger
from app.storage import read_json, write_json_atomic

log = get_logger("проекты")

SCHEMA_VERSION = 1
MANIFEST_NAME = "project.json"

_BAD_CHARS = re.compile(r"[^\w\-. ]", re.UNICODE)
_SPACES = re.compile(r"\s+")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_slug(name: str) -> str:
    """Имя проекта → безопасное имя папки."""
    cleaned = _BAD_CHARS.sub("", name).strip(" .")
    cleaned = _SPACES.sub("_", cleaned)
    return cleaned[:60]


def empty_manifest(title: str, slug: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "slug": slug,
        "title": title,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "settings": {
            "subs": True,
            "video_width": config.video_width,
            "video_height": config.video_height,
            "fps": config.fps,
            "zoom_max": config.zoom_max,
        },
        "images": [],
        "script": {"raw": "", "updated_at": None},
        "segments": [],
        "clips": [],
        "renders": [],
    }


@dataclass
class Project:
    slug: str
    dir: Path
    data: dict[str, Any]

    # ---------- пути ----------
    @property
    def title(self) -> str:
        return self.data.get("title") or self.slug

    @property
    def manifest_path(self) -> Path:
        return self.dir / MANIFEST_NAME

    @property
    def images_dir(self) -> Path:
        return self.dir / "images"

    @property
    def audio_dir(self) -> Path:
        return self.dir / "audio"

    @property
    def render_dir(self) -> Path:
        return self.dir / "render"

    @property
    def clips_dir(self) -> Path:
        return self.render_dir / "clips"

    @property
    def tmp_dir(self) -> Path:
        return self.dir / "tmp"

    def ensure_dirs(self) -> None:
        for path in (self.images_dir, self.audio_dir, self.clips_dir, self.render_dir, self.tmp_dir):
            path.mkdir(parents=True, exist_ok=True)

    # ---------- сохранение ----------
    def save(self) -> None:
        self.data["updated_at"] = now_iso()
        write_json_atomic(self.manifest_path, self.data)
        log.debug("Манифест проекта «%s» сохранён", self.title)

    # ---------- картинки ----------
    @property
    def images(self) -> list[dict[str, Any]]:
        return self.data.setdefault("images", [])

    def image_by_number(self, number: int) -> Optional[dict[str, Any]]:
        for item in self.images:
            if item.get("n") == number:
                return item
        return None

    def next_image_number(self) -> int:
        used = [item.get("n", 0) for item in self.images]
        return (max(used) + 1) if used else 1

    def image_path(self, number: int) -> Optional[Path]:
        item = self.image_by_number(number)
        if not item:
            return None
        return self.images_dir / item["file"]


OVERRIDABLE = {
    "video_width": "video_width",
    "video_height": "video_height",
    "fps": "fps",
    "zoom_max": "zoom_max",
    "zoom_every": "zoom_every",
    "zoom_prescale_width": "zoom_prescale_width",
    "render_preset_clip": "render_preset_clip",
}


def apply_settings(project: Project) -> None:
    """Подтягивает настройки проекта поверх общих.

    Разрешение, кадры и параметры зума живут в проекте: если поменять их
    в .env, старые проекты не поедут.
    """
    settings = project.data.get("settings") or {}
    for key, attribute in OVERRIDABLE.items():
        if key in settings and settings[key] is not None:
            setattr(config, attribute, settings[key])


def reset_settings() -> None:
    """Возвращает общие настройки из .env (после работы с проектом)."""
    fresh = Config()
    for attribute in OVERRIDABLE.values():
        setattr(config, attribute, getattr(fresh, attribute))


# ---------------------------------------------------------------- реестр


def projects_root() -> Path:
    config.projects_dir.mkdir(parents=True, exist_ok=True)
    return config.projects_dir


def list_projects() -> list[Project]:
    out: list[Project] = []
    for child in sorted(projects_root().iterdir()):
        if not child.is_dir():
            continue
        data = read_json(child / MANIFEST_NAME)
        if not data:
            continue
        out.append(Project(slug=child.name, dir=child, data=data))
    out.sort(key=lambda p: p.data.get("updated_at", ""), reverse=True)
    return out


def load_project(slug: str) -> Optional[Project]:
    path = projects_root() / slug
    data = read_json(path / MANIFEST_NAME)
    if not data:
        return None
    return Project(slug=slug, dir=path, data=data)


def find_project(name: str) -> Optional[Project]:
    """Ищем по имени папки или по названию, без учёта регистра."""
    slug = make_slug(name)
    direct = load_project(slug)
    if direct:
        return direct
    needle = name.strip().lower()
    for project in list_projects():
        if project.slug.lower() == needle or project.title.strip().lower() == needle:
            return project
    return None


def create_project(name: str) -> Project:
    slug = make_slug(name)
    if not slug:
        raise ValueError("В названии нет ни одной подходящей буквы или цифры")
    path = projects_root() / slug
    if path.exists():
        raise FileExistsError(f"Проект «{slug}» уже есть")
    project = Project(slug=slug, dir=path, data=empty_manifest(name.strip(), slug))
    project.ensure_dirs()
    project.save()
    log.info("Создан проект «%s» (папка %s)", project.title, path)
    return project


def delete_project(project: Project) -> None:
    shutil.rmtree(project.dir, ignore_errors=True)
    log.info("Проект «%s» удалён", project.title)
    if get_active_slug() == project.slug:
        set_active_slug(None)


# ---------------------------------------------------------------- активный проект


def get_active_slug() -> Optional[str]:
    state = read_json(config.state_file, default={}) or {}
    return state.get("active")


def set_active_slug(slug: Optional[str]) -> None:
    state = read_json(config.state_file, default={}) or {}
    state["active"] = slug
    write_json_atomic(config.state_file, state)


def get_active_project() -> Optional[Project]:
    slug = get_active_slug()
    if not slug:
        return None
    project = load_project(slug)
    if project is None:
        log.warning("Активный проект «%s» пропал с диска", slug)
        set_active_slug(None)
    return project
