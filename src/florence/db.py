"""SQLite storage. Append-only for anything Dana tells us."""
from __future__ import annotations

import json
import os
import sqlite3
import re
import threading
from contextvars import ContextVar
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_msg_id TEXT UNIQUE,
  direction TEXT NOT NULL CHECK (direction IN ('in','out')),
  kind TEXT NOT NULL DEFAULT 'text',
  body TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'sent',
  processed INTEGER NOT NULL DEFAULT 0,
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS reactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id INTEGER NOT NULL REFERENCES messages(id),
  reaction TEXT NOT NULL,
  created_at TEXT NOT NULL,
  processed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS entries (
  row_id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  type TEXT NOT NULL,
  when_text TEXT,
  start_utc TEXT,
  end_utc TEXT,
  precision TEXT NOT NULL,
  details TEXT NOT NULL DEFAULT '{}',
  evidence TEXT NOT NULL,
  source_message_ids TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL CHECK (status IN ('active','superseded','retracted')),
  change_reason TEXT,
  created_at TEXT NOT NULL,
  UNIQUE (entry_id, version)
);
CREATE INDEX IF NOT EXISTS entries_active ON entries(status, start_utc);
CREATE TABLE IF NOT EXISTS meds (
  row_id INTEGER PRIMARY KEY AUTOINCREMENT,
  med_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  name TEXT NOT NULL,
  dose_amount REAL,
  dose_unit TEXT,
  times_local TEXT NOT NULL DEFAULT '[]',
  times_confirmed INTEGER NOT NULL DEFAULT 0,
  effective_from TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('active','superseded','stopped')),
  evidence TEXT NOT NULL,
  source_message_ids TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  UNIQUE (med_id, version)
);
CREATE TABLE IF NOT EXISTS dose_slots (
  slot_key TEXT PRIMARY KEY,
  med_id TEXT NOT NULL,
  med_version INTEGER NOT NULL,
  local_date TEXT NOT NULL,
  local_time TEXT NOT NULL,
  scheduled_utc TEXT NOT NULL,
  reminded_at TEXT,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','taken','missed','skipped')),
  resolved_at TEXT,
  reminder_message_id INTEGER
);
CREATE TABLE IF NOT EXISTS pending (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  payload TEXT NOT NULL,
  question_message_id INTEGER,
  created_at TEXT NOT NULL,
  resolved_at TEXT,
  resolution TEXT
);
CREATE TABLE IF NOT EXISTS onepagers (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  visit_date TEXT,
  doctor TEXT,
  html TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checkins (
  local_date TEXT PRIMARY KEY,
  sent_at TEXT NOT NULL,
  message_id INTEGER
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

# One family per demo visitor. Unset means the default database (tests, scripts, curl).
family: ContextVar[str | None] = ContextVar("family", default=None)
_families: dict[str, sqlite3.Connection] = {}
MAX_FAMILIES = int(os.environ.get("FLORENCE_MAX_FAMILIES", "500"))
FAMILY_ID = re.compile(r"[0-9a-f]{16}")


def db_path() -> Path:
    return Path(os.environ.get("FLORENCE_DB", "data/florence.db"))


def _open(target: str) -> sqlite3.Connection:
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(target, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL") if target != ":memory:" else None
    c.execute("PRAGMA foreign_keys=ON")
    c.executescript(SCHEMA)
    return c


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open (or reopen) the default connection. ':memory:' for tests."""
    global _conn
    with _lock:
        _conn = _open(str(path or db_path()))
        _families.clear()
        return _conn


def families_dir() -> Path:
    return Path(os.environ.get("FLORENCE_FAMILIES_DIR", str(db_path().parent / "families")))


def open_family(fid: str) -> tuple[sqlite3.Connection, bool] | None:
    """The family's own database, opened once. Returns (conn, is_new), or None if fid is bad or we're full."""
    if not FAMILY_ID.fullmatch(fid):
        return None
    with _lock:
        if fid in _families:
            return _families[fid], False
        path = families_dir() / f"{fid}.db"
        is_new = not path.exists()
        if is_new and families_dir().exists() and len(list(families_dir().glob("*.db"))) >= MAX_FAMILIES:
            return None
        _families[fid] = _open(str(path))
        return _families[fid], is_new


def open_families() -> list[str]:
    """Every family on disk, so reminders keep firing after a restart."""
    with _lock:
        if families_dir().exists():
            for p in sorted(families_dir().glob("*.db"))[:MAX_FAMILIES]:
                if p.stem not in _families and FAMILY_ID.fullmatch(p.stem):
                    _families[p.stem] = _open(str(p))
        return list(_families)


def conn() -> sqlite3.Connection:
    fid = family.get()
    if fid is not None and fid in _families:
        return _families[fid]
    return _conn or connect()


class tx:
    """Serialized write transaction: `with tx() as c: ...`."""

    def __enter__(self) -> sqlite3.Connection:
        _lock.acquire()
        self.c = conn()
        self.c.execute("BEGIN IMMEDIATE")
        return self.c

    def __exit__(self, exc_type, *_):
        try:
            self.c.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            _lock.release()
        return False


def reset() -> None:
    with _lock:
        c = conn()
        for t in ("reactions", "messages", "entries", "meds", "dose_slots", "pending", "onepagers", "checkins", "kv"):
            c.execute(f"DELETE FROM {t}")
        c.execute("DELETE FROM sqlite_sequence")


def dumps(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def loads(s: str | None):
    return json.loads(s) if s else None
