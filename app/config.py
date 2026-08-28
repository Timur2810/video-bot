"""Настройки бота. Всё читается из .env, чтобы ничего не править в коде."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _int(name: str, default: int) -> int:
    raw = _str(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = _str(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _str(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on", "да"}


def _path(name: str, default: str) -> Path:
    raw = _str(name) or default
    p = Path(raw)
    return p if p.is_absolute() else (BASE_DIR / p)


def _ids(name: str) -> list[int]:
    raw = _str(name)
    out: list[int] = []
    for chunk in raw.replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            out.append(int(chunk))
    return out


@dataclass
class Config:
    # --- Telegram ---
    bot_token: str = field(default_factory=lambda: _str("BOT_TOKEN"))
    allowed_user_ids: list[int] = field(default_factory=lambda: _ids("ALLOWED_USER_IDS"))

    # --- Папки ---
    data_dir: Path = field(default_factory=lambda: _path("DATA_DIR", "data"))

    # --- Картинки ---
    min_image_width: int = field(default_factory=lambda: _int("MIN_IMAGE_WIDTH", 2150))
    # сколько секунд ждать после последней картинки, прежде чем слать контрольный лист
    batch_quiet_seconds: float = field(default_factory=lambda: _float("BATCH_QUIET_SECONDS", 2.5))
    # сколько картинок помещается на один контрольный лист
    sheet_max_items: int = field(default_factory=lambda: _int("SHEET_MAX_ITEMS", 24))

    # --- Видео ---
    video_width: int = field(default_factory=lambda: _int("VIDEO_WIDTH", 1920))
    video_height: int = field(default_factory=lambda: _int("VIDEO_HEIGHT", 1080))
    fps: int = field(default_factory=lambda: _int("FPS", 30))
    zoom_max: float = field(default_factory=lambda: _float("ZOOM_MAX", 1.12))
    # зум на каждой N-й картинке: 3 — на каждой третьей, 1 — на всех, 0 — нигде
    zoom_every: int = field(default_factory=lambda: _int("ZOOM_EVERY", 3))
    zoom_prescale_width: int = field(default_factory=lambda: _int("ZOOM_PRESCALE_WIDTH", 8000))
    xfade_seconds: float = field(default_factory=lambda: _float("XFADE_SECONDS", 0.4))
    render_preset_clip: str = field(default_factory=lambda: _str("RENDER_PRESET_CLIP", "medium"))
    render_crf_clip: int = field(default_factory=lambda: _int("RENDER_CRF_CLIP", 18))
    render_preset_final: str = field(default_factory=lambda: _str("RENDER_PRESET_FINAL", "veryfast"))
    render_crf_final: int = field(default_factory=lambda: _int("RENDER_CRF_FINAL", 20))

    # --- Озвучка ---
    tts_provider: str = field(default_factory=lambda: _str("TTS_PROVIDER", "kokoro").lower())
    segment_pause: float = field(default_factory=lambda: _float("SEGMENT_PAUSE", 0.35))
    edge_voice: str = field(default_factory=lambda: _str("EDGE_VOICE", "en-US-ChristopherNeural"))
    edge_rate: str = field(default_factory=lambda: _str("EDGE_RATE", "+0%"))
    edge_pitch: str = field(default_factory=lambda: _str("EDGE_PITCH", "+0Hz"))
    edge_volume: str = field(default_factory=lambda: _str("EDGE_VOLUME", "+0%"))
    kokoro_voice: str = field(default_factory=lambda: _str("KOKORO_VOICE", "af_heart"))
    kokoro_speed: float = field(default_factory=lambda: _float("KOKORO_SPEED", 1.0))
    kokoro_device: str = field(default_factory=lambda: _str("KOKORO_DEVICE", "cpu"))
    align_bundle: str = field(default_factory=lambda: _str("ALIGN_BUNDLE", "MMS_FA"))
    align_device: str = field(default_factory=lambda: _str("ALIGN_DEVICE", "cpu"))
    eleven_api_key: str = field(default_factory=lambda: _str("ELEVENLABS_API_KEY"))
    eleven_voice_id: str = field(default_factory=lambda: _str("ELEVENLABS_VOICE_ID"))
    eleven_model: str = field(default_factory=lambda: _str("ELEVENLABS_MODEL", "eleven_multilingual_v2"))
    eleven_stability: float = field(default_factory=lambda: _float("ELEVENLABS_STABILITY", 0.5))
    eleven_similarity: float = field(default_factory=lambda: _float("ELEVENLABS_SIMILARITY", 0.75))

    # --- Субтитры ---
    subs_font: str = field(default_factory=lambda: _str("SUBS_FONT", "DejaVu Sans"))
    subs_size: int = field(default_factory=lambda: _int("SUBS_SIZE", 72))
    subs_margin: int = field(default_factory=lambda: _int("SUBS_MARGIN", 90))
    subs_outline: int = field(default_factory=lambda: _int("SUBS_OUTLINE", 4))
    subs_words: int = field(default_factory=lambda: _int("SUBS_WORDS", 4))
    subs_highlight: str = field(default_factory=lambda: _str("SUBS_HIGHLIGHT", "FFD60A"))

    # --- Предупреждения сухого прогона ---
    warn_short_seconds: float = field(default_factory=lambda: _float("WARN_SHORT_SECONDS", 4.0))
    warn_long_seconds: float = field(default_factory=lambda: _float("WARN_LONG_SECONDS", 15.0))

    # --- Раздача готовых роликов ---
    public_dir: Path = field(default_factory=lambda: _path("PUBLIC_DIR", "data/public"))
    public_port: int = field(default_factory=lambda: _int("PUBLIC_PORT", 8080))
    public_base_url: str = field(default_factory=lambda: _str("PUBLIC_BASE_URL").rstrip("/"))
    link_ttl_days: int = field(default_factory=lambda: _int("LINK_TTL_DAYS", 7))

    # --- Напоминание про почасовой сервер ---
    remind_hours: float = field(default_factory=lambda: _float("REMIND_HOURS", 0))
    hourly_cost: float = field(default_factory=lambda: _float("SERVER_COST_PER_HOUR", 0))

    # --- Разное ---
    ffmpeg: str = field(default_factory=lambda: _str("FFMPEG_BIN", "ffmpeg"))
    ffprobe: str = field(default_factory=lambda: _str("FFPROBE_BIN", "ffprobe"))
    log_level: str = field(default_factory=lambda: _str("LOG_LEVEL", "INFO").upper())

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"


config = Config()
