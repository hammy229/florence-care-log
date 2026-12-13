"""One clock for the whole app, so demos and tests can move time."""
from __future__ import annotations

from datetime import datetime, timezone

_fake_now: datetime | None = None


def now() -> datetime:
    return _fake_now if _fake_now is not None else datetime.now(timezone.utc)


def set_now(value: datetime | None) -> None:
    global _fake_now
    if value is not None and value.tzinfo is None:
        raise ValueError("fake clock needs a timezone-aware datetime")
    _fake_now = value.astimezone(timezone.utc) if value else None


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None
