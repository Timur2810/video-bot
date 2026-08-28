"""Раздача готовых роликов ссылкой.

Телеграм не пропускает файлы больше 50 МБ, поэтому готовый ролик кладём
в папку раздачи под случайным именем и присылаем ссылку. Через несколько дней
файл удаляется сам.
"""

from __future__ import annotations

import secrets
import shutil
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.config import config
from app.logs import get_logger
from app.projects import Project, now_iso
from app.storage import human_size

log = get_logger("раздача")


@dataclass
class Published:
    url: str
    path: Path
    size: int
    days: int

    @property
    def human(self) -> str:
        return human_size(self.size)


TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def latin_name(name: str) -> str:
    """Имя проекта → латиницей, чтобы ссылка была без кракозябр."""
    out: list[str] = []
    for char in name.lower():
        if char in TRANSLIT:
            out.append(TRANSLIT[char])
        elif char.isascii() and (char.isalnum() or char in "-_"):
            out.append(char)
        else:
            out.append("_")
    cleaned = "".join(out).strip("_")[:40]
    return cleaned or "video"


def public_dir() -> Path:
    path = config.public_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def guess_base_url() -> str:
    """Если адрес не указан в .env, пробуем угадать по сетевому интерфейсу."""
    if config.public_base_url:
        return config.public_base_url
    address = "127.0.0.1"
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        address = probe.getsockname()[0]
        probe.close()
    except OSError:
        log.warning("Не смог определить адрес сервера — впиши PUBLIC_BASE_URL в .env")
    return f"http://{address}:{config.public_port}"


def cleanup_old(days: Optional[int] = None) -> int:
    """Удаляет ролики старше срока жизни ссылок."""
    ttl_days = days if days is not None else config.link_ttl_days
    deadline = time.time() - ttl_days * 86400
    removed = 0
    for item in public_dir().iterdir():
        if item.is_file() and item.stat().st_mtime < deadline:
            item.unlink(missing_ok=True)
            removed += 1
    if removed:
        log.info("Удалено просроченных роликов: %s", removed)
    return removed


def publish(project: Project, video: Path) -> Published:
    """Кладёт ролик в раздачу под случайным именем и возвращает ссылку."""
    cleanup_old()

    token = secrets.token_urlsafe(12).replace("-", "").replace("_", "")
    name = f"{latin_name(project.slug)}_{token}.mp4"
    target = public_dir() / name
    shutil.copy2(video, target)

    size = target.stat().st_size
    url = f"{guess_base_url().rstrip('/')}/files/{name}"

    record = {
        "file": name,
        "url": url,
        "size": size,
        "created_at": now_iso(),
        "days": config.link_ttl_days,
    }
    project.data.setdefault("renders", []).insert(0, record)
    project.data["renders"] = project.data["renders"][:10]
    project.save()

    log.info("Ролик выложен: %s (%s)", name, human_size(size))
    return Published(url=url, path=target, size=size, days=config.link_ttl_days)
