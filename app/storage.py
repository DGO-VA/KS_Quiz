from __future__ import annotations

import re
import uuid
from pathlib import Path

from flask import abort, current_app, send_file

NAME_RE = re.compile(r"^[a-f0-9]{32}\.[a-z0-9]{1,5}$")

MIME_EXT = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "audio/mp4": "m4a",
    "video/mp4": "mp4",
    "video/webm": "webm",
}


def data_root() -> Path:
    path = Path(current_app.config["DATA_DIR"])
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_dirs() -> None:
    for name in ("media", "answers", "photos", "session_media", "certs", "backups"):
        (data_root() / name).mkdir(parents=True, exist_ok=True)


def media_dir() -> Path:
    path = data_root() / "media"
    path.mkdir(parents=True, exist_ok=True)
    return path


def answers_dir() -> Path:
    path = data_root() / "answers"
    path.mkdir(parents=True, exist_ok=True)
    return path


def photos_dir() -> Path:
    path = data_root() / "photos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def session_media_dir(conduct_id: int) -> Path:
    path = data_root() / "session_media" / str(conduct_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def sniff(data: bytes, hint: str = "") -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "audio/wav"
    if data.startswith(b"ID3") or (len(data) > 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if data.startswith(b"OggS"):
        return "audio/ogg"
    if data.startswith(b"\x1aE\xdf\xa3"):
        head = data[:4096].lower()
        if b"opus" in head or b"vorbis" in head:
            return "audio/webm"
        if b"vp8" in head or b"vp9" in head or b"av01" in head:
            return "video/webm"
        if hint.startswith("audio"):
            return "audio/webm"
        return "video/webm"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        if hint.startswith("audio") or b"M4A" in data[:32]:
            return "audio/mp4"
        return "video/mp4"
    return None


def kind_of(mime: str) -> str | None:
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    return None


def store_bytes(folder: Path, data: bytes, mime: str) -> str:
    ext = MIME_EXT.get(mime)
    if not ext:
        raise ValueError("Такой файл сохранить нельзя.")
    name = f"{uuid.uuid4().hex}.{ext}"
    (folder / name).write_bytes(data)
    return name


def delete_named(folder: Path, name: str | None) -> None:
    if not name or not NAME_RE.fullmatch(name):
        return
    path = folder / name
    if path.is_file():
        path.unlink()


def safe_path(folder: Path, name: str) -> Path:
    if not NAME_RE.fullmatch(name or ""):
        abort(404)
    path = (folder / name).resolve()
    root = folder.resolve()
    if root not in path.parents or not path.is_file():
        abort(404)
    return path


def send_named(folder: Path, name: str, mime: str | None = None, download_name: str | None = None):
    path = safe_path(folder, name)
    return send_file(path, mimetype=mime or None, download_name=download_name, conditional=True)
