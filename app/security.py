from __future__ import annotations

import hashlib
import secrets
import time

from flask import abort, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models import Setting

_FAILS: dict[str, tuple[int, float]] = {}


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(16)


def new_rejoin_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(6))


def csrf_token() -> str:
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def csrf_ok() -> bool:
    expected = session.get("_csrf") or ""
    sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token") or ""
    if not expected or not sent or len(sent) != len(expected):
        return False
    return secrets.compare_digest(sent, expected)


def reject_csrf():
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=False, error="Форма устарела. Обновите страницу."), 400
    abort(400)


def client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "local"


def login_blocked(ip: str | None = None) -> bool:
    count, until = _FAILS.get(ip or client_ip(), (0, 0))
    return time.time() < until and count >= 8


def mark_login_fail(ip: str | None = None) -> None:
    key = ip or client_ip()
    count, until = _FAILS.get(key, (0, 0))
    if time.time() > until:
        count = 0
    count += 1
    lock_until = time.time() + 60 if count >= 8 else 0
    _FAILS[key] = (count, lock_until)


def clear_login_fail(ip: str | None = None) -> None:
    _FAILS.pop(ip or client_ip(), None)


def password_matches(password: str) -> bool:
    row = db.session.get(Setting, "admin_password_hash")
    if row is None or not password:
        return False
    return check_password_hash(row.value, password)


def set_admin_password(password: str) -> None:
    hashed = generate_password_hash(password)
    row = db.session.get(Setting, "admin_password_hash")
    if row is None:
        db.session.add(Setting(key="admin_password_hash", value=hashed))
    else:
        row.value = hashed
    db.session.commit()


def safe_next(value: str | None, fallback: str) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return fallback
