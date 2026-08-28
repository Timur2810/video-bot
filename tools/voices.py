#!/usr/bin/env python3
"""Список голосов Microsoft для TTS_PROVIDER=edge.

    python3 tools/voices.py          — только английские
    python3 tools/voices.py --all    — все языки
"""

from __future__ import annotations

import asyncio
import sys


async def main() -> None:
    try:
        import edge_tts
    except ImportError:
        print("Не установлен edge-tts. Поставь: pip install edge-tts")
        raise SystemExit(1)

    show_all = "--all" in sys.argv
    voices = await edge_tts.list_voices()
    voices.sort(key=lambda item: (item.get("Locale", ""), item.get("ShortName", "")))

    shown = 0
    for voice in voices:
        locale = voice.get("Locale", "")
        if not show_all and not locale.startswith("en-"):
            continue
        gender = "мужской" if voice.get("Gender") == "Male" else "женский"
        name = voice.get("ShortName", "")
        tags = ", ".join((voice.get("VoiceTag") or {}).get("VoicePersonalities") or [])
        print(f"{name:<32} {gender:<8} {locale:<8} {tags}")
        shown += 1

    print()
    print(f"Всего голосов: {shown}")
    print("Понравившийся впиши в .env строкой EDGE_VOICE=<имя> и перезапусти бота.")


if __name__ == "__main__":
    asyncio.run(main())
