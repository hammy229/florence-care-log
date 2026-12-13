"""One clock for the whole app, so demos and tests can move time."""
from __future__ import annotations

from datetime import datetime, timezone

_fake_now: datetime | None = None
_fake_by_family: dict[str, datetime] = {}  # each demo family can move its own clock


def _family() -> str | None:
    from .db import family
    return family.get()


def now() -> datetime:
    fid = _family()
    fake = _fake_by_family.get(fid) if fid is not None else _fake_now
    return fake if fake is not None else datetime.now(timezone.utc)


def set_now(value: datetime | None) -> None:
    global _fake_now
    if value is not None and value.tzinfo is None:
        raise ValueError("fake clock needs a timezone-aware datetime")
    v = value.astimezone(timezone.utc) if value else None
    fid = _family()
    if fid is None:
        _fake_now = v
    elif v is None:
        _fake_by_family.pop(fid, None)
    else:
        _fake_by_family[fid] = v


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None
