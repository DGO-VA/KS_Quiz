"""Длина аудиофайла. Для экзамена аудирование занимает ровно её."""

from __future__ import annotations

import wave
from pathlib import Path


def audio_seconds(path: Path) -> int | None:
    if not path.is_file():
        return None
    if path.suffix.lower() == ".wav":
        seconds = _wav_seconds(path)
        if seconds:
            return seconds
    try:
        from mutagen import File
    except ImportError:
        return None
    try:
        audio = File(path)
    except Exception:
        return None
    length = getattr(getattr(audio, "info", None), "length", None)
    if not length:
        return None
    return max(1, int(round(float(length))))


def _wav_seconds(path: Path) -> int | None:
    try:
        with wave.open(str(path)) as handle:
            rate = handle.getframerate() or 0
            frames = handle.getnframes()
    except (wave.Error, EOFError):
        return None
    if rate <= 0:
        return None
    return max(1, int(round(frames / rate)))
