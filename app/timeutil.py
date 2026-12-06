from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import current_app


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def app_timezone() -> ZoneInfo:
    name = "Europe/Moscow"
    try:
        name = current_app.config.get("TIMEZONE") or name
    except RuntimeError:
        pass
    return ZoneInfo(name)


def to_local(value: datetime | None) -> datetime | None:
    value = as_utc(value)
    if value is None:
        return None
    return value.astimezone(app_timezone())
