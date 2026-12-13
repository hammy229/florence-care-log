"""Everything Dana tells us, versioned. Nothing is updated in place: a correction
adds a new version and marks the old one superseded, so history is never lost."""
from __future__ import annotations

import time as _time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from . import clock
from .db import conn, dumps, loads, tx
from .extract import MEDS, TZ

DEFAULT_TIMES = {"morning": "08:00", "afternoon": "13:00", "evening": "20:00"}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


# ---------------------------------------------------------------- messages


def add_message(direction: str, body: str, *, kind: str = "text", meta: dict | None = None,
                client_msg_id: str | None = None, status: str = "sent", processed: bool = False) -> tuple[int, bool]:
    """Insert a message. Same client_msg_id twice returns (first_id, True)."""
    meta = dict(meta or {})
    meta.setdefault("_wall", _time.time())
    with tx() as c:
        if client_msg_id:
            row = c.execute("SELECT id FROM messages WHERE client_msg_id = ?", (client_msg_id,)).fetchone()
            if row:
                return row["id"], True
        cur = c.execute(
            "INSERT INTO messages (client_msg_id, direction, kind, body, created_at, status, processed, meta) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (client_msg_id, direction, kind, body, clock.iso(clock.now()), status, 1 if processed else 0, dumps(meta)),
        )
        return cur.fetchone()["id"], False


def say(body: str, **meta) -> int:
    """Florence sends a message."""
    mid, _ = add_message("out", body, meta={k: v for k, v in meta.items() if v is not None}, processed=True)
    return mid


def message_row(r) -> dict:
    meta = loads(r["meta"]) or {}
    meta.pop("_wall", None)
    reactions = [x["reaction"] for x in conn().execute(
        "SELECT reaction FROM reactions WHERE message_id = ? ORDER BY id", (r["id"],))]
    return {"id": r["id"], "direction": r["direction"], "kind": r["kind"], "body": r["body"],
            "created_at": r["created_at"], "status": r["status"], "reactions": reactions, "meta": meta}


def list_messages(after: int = 0, limit: int = 500) -> list[dict]:
    rows = conn().execute("SELECT * FROM messages WHERE id > ? ORDER BY id LIMIT ?", (after, limit)).fetchall()
    return [message_row(r) for r in rows]


def get_message(mid: int) -> dict | None:
    r = conn().execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
    return message_row(r) if r else None


# ---------------------------------------------------------------- entries


def entry_row(r) -> dict:
    return {
        "entry_id": r["entry_id"], "version": r["version"], "type": r["type"],
        "when": {"text": r["when_text"], "start": r["start_utc"], "end": r["end_utc"], "precision": r["precision"]},
        "details": loads(r["details"]) or {}, "evidence": r["evidence"],
        "source_message_ids": loads(r["source_message_ids"]) or [], "status": r["status"],
        "change_reason": r["change_reason"], "created_at": r["created_at"],
    }


def active_entries(since: str | None = None, until: str | None = None, types: tuple[str, ...] | None = None) -> list[dict]:
    q = "SELECT * FROM entries WHERE status = 'active'"
    args: list = []
    if since:
        q += " AND start_utc >= ?"
        args.append(since)
    if until:
        q += " AND start_utc < ?"
        args.append(until)
    if types:
        q += f" AND type IN ({','.join('?' * len(types))})"
        args.extend(types)
    q += " ORDER BY start_utc DESC, row_id DESC"
    return [entry_row(r) for r in conn().execute(q, args)]


def recent_context(n: int = 5) -> list[dict]:
    """Most recently *written* active entries: what 'that' most likely refers to."""
    rows = conn().execute(
        "SELECT * FROM entries WHERE status = 'active' AND type != 'question' ORDER BY row_id DESC LIMIT ?", (n,)).fetchall()
    return [entry_row(r) for r in rows]


def history(entry_id: str) -> list[dict]:
    rows = conn().execute("SELECT * FROM entries WHERE entry_id = ? ORDER BY version DESC", (entry_id,)).fetchall()
    return [entry_row(r) for r in rows]


def insert_entry(c, entry_id: str, version: int, typ: str, when: dict, details: dict, evidence: str,
                 source_ids: list[int], status: str = "active", reason: str | None = None) -> None:
    c.execute(
        "INSERT INTO entries (entry_id, version, type, when_text, start_utc, end_utc, precision, details, evidence, "
        "source_message_ids, status, change_reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (entry_id, version, typ, when.get("text"), when.get("start"), when.get("end"), when.get("precision", "unknown"),
         dumps(details), evidence, dumps(source_ids), status, reason, clock.iso(clock.now())),
    )


def add_entry(op: dict, source_ids: list[int]) -> dict:
    eid = new_id("e")
    with tx() as c:
        insert_entry(c, eid, 1, op["type"], op["when"], op.get("details") or {}, op["evidence"], source_ids)
    return history(eid)[0]


def _find_target(op: dict) -> dict | None:
    target = op.get("target") or "last"
    if target != "last":
        rows = history(target)
        return rows[0] if rows and rows[0]["status"] == "active" else None
    match = op.get("match") or {}
    for e in recent_context(10):
        if all(e.get(k) == v or e["details"].get(k) == v for k, v in match.items()):
            return e
    return None


def correct_entry(op: dict, source_ids: list[int]) -> tuple[dict, dict] | None:
    """New version with the changes; old version kept as superseded. Returns (old, new)."""
    old = _find_target(op)
    if not old:
        return None
    changes = op.get("changes") or {}
    typ = changes.get("type", old["type"])
    when = changes.get("when") or old["when"]
    details = dict(old["details"])
    for k in ("duration_sec", "duration_approx", "count", "quality"):
        if k in changes:
            details[k] = changes[k]
    if typ != old["type"]:
        # Fields that only make sense for the old type go away; the old version still has them.
        keep = {"seizure": {"count", "duration_sec", "duration_approx", "descriptors", "rescue_med"},
                "fall": {"count", "injury"}, "mood": {"mood", "quality", "duration_sec", "duration_approx"}}.get(typ)
        details = {k: v for k, v in details.items() if keep is None or k in keep or k in changes}
    with tx() as c:
        cur = c.execute("UPDATE entries SET status = 'superseded' WHERE entry_id = ? AND version = ? AND status = 'active'",
                        (old["entry_id"], old["version"]))
        if cur.rowcount != 1:
            return None
        insert_entry(c, old["entry_id"], old["version"] + 1, typ, when, details,
                     f'{old["evidence"]} | correction: {op["evidence"]}',
                     old["source_message_ids"] + source_ids, reason=op["evidence"])
    return old, history(old["entry_id"])[0]


def retract_entry(op: dict, source_ids: list[int]) -> dict | None:
    old = _find_target(op)
    if not old:
        return None
    with tx() as c:
        cur = c.execute("UPDATE entries SET status = 'superseded' WHERE entry_id = ? AND version = ? AND status = 'active'",
                        (old["entry_id"], old["version"]))
        if cur.rowcount != 1:
            return None
        insert_entry(c, old["entry_id"], old["version"] + 1, old["type"], old["when"], old["details"],
                     old["evidence"], old["source_message_ids"] + source_ids, status="retracted", reason=op.get("evidence"))
    return old


def restore_entry(entry_id: str, source_ids: list[int]) -> dict | None:
    """Undo a retraction: bring back the last real version as a new version."""
    rows = history(entry_id)
    if not rows or rows[0]["status"] != "retracted":
        return None
    prev = next((r for r in rows[1:] if r["status"] == "superseded"), None)
    if not prev:
        return None
    with tx() as c:
        c.execute("UPDATE entries SET status = 'superseded' WHERE entry_id = ? AND version = ?", (entry_id, rows[0]["version"]))
        insert_entry(c, entry_id, rows[0]["version"] + 1, prev["type"], prev["when"], prev["details"], prev["evidence"],
                     rows[0]["source_message_ids"] + source_ids, reason="undo")
    return history(entry_id)[0]


# ---------------------------------------------------------------- meds


def med_key(name: str | None) -> str | None:
    return MEDS.get(name.lower(), name.lower()) if name else None


def med_row(r) -> dict:
    return {"med_id": r["med_id"], "version": r["version"], "name": r["name"], "dose_amount": r["dose_amount"],
            "dose_unit": r["dose_unit"], "times_local": loads(r["times_local"]) or [],
            "times_confirmed": bool(r["times_confirmed"]), "effective_from": r["effective_from"],
            "status": r["status"], "evidence": r["evidence"], "created_at": r["created_at"]}


def active_meds() -> list[dict]:
    return [med_row(r) for r in conn().execute("SELECT * FROM meds WHERE status = 'active' ORDER BY name")]


def med_history(med_id: str | None = None) -> list[dict]:
    if med_id:
        rows = conn().execute("SELECT * FROM meds WHERE med_id = ? ORDER BY version DESC", (med_id,))
    else:
        rows = conn().execute("SELECT * FROM meds ORDER BY effective_from, med_id, version")
    return [med_row(r) for r in rows]


def find_med(name: str | None) -> dict | None:
    key = med_key(name)
    for m in active_meds():
        if med_key(m["name"]) == key:
            return m
    return None


def set_med(op: dict, source_ids: list[int]) -> tuple[dict | None, dict]:
    """Create or change a regimen. Returns (previous_version_or_None, new_version)."""
    prev = find_med(op.get("name")) if op.get("name") else None
    if not op.get("name"):
        actives = active_meds()
        if len(actives) == 1:
            prev = actives[0]
        else:
            raise LookupError("which medication?")
    name = op.get("name") or prev["name"]
    times = op.get("times_local")
    confirmed = op["times_confirmed"] if "times_confirmed" in op else bool(times)
    if not times:
        if op.get("times_text"):
            times = sorted({DEFAULT_TIMES.get(t, "08:00") for t in op["times_text"]})
            confirmed = False
        elif prev:
            times, confirmed = prev["times_local"], prev["times_confirmed"]
        else:
            times, confirmed = [], False
    times = _valid_times(times)
    dose = op.get("dose_amount") if op.get("dose_amount") is not None else (prev["dose_amount"] if prev else None)
    unit = op.get("dose_unit") or (prev["dose_unit"] if prev and op.get("dose_amount") in (None, prev["dose_amount"]) else None)
    if prev and not op.get("dose_unit") and op.get("dose_amount") is not None and prev["dose_unit"]:
        unit = prev["dose_unit"]  # "actually it's 10 now" keeps the unit she already gave
    with tx() as c:
        if prev:
            c.execute("UPDATE meds SET status = 'superseded' WHERE med_id = ? AND version = ? AND status = 'active'",
                      (prev["med_id"], prev["version"]))
        mid = prev["med_id"] if prev else new_id("m")
        ver = prev["version"] + 1 if prev else 1
        c.execute(
            "INSERT INTO meds (med_id, version, name, dose_amount, dose_unit, times_local, times_confirmed, effective_from, "
            "status, evidence, source_message_ids, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, ver, name, dose, unit, dumps(times), 1 if confirmed else 0, op["effective_from"], "active",
             op["evidence"], dumps(source_ids), clock.iso(clock.now())),
        )
        # Unsent reminders from the new effective date on are rebuilt from the new version.
        # Doses before that date keep the old version's schedule.
        c.execute("DELETE FROM dose_slots WHERE med_id = ? AND reminded_at IS NULL AND scheduled_utc > ? AND local_date >= ?",
                  (mid, clock.iso(clock.now()), op["effective_from"]))
    return prev, med_history(mid)[0]


def _valid_times(times: list[str] | None) -> list[str]:
    import re as _re
    out = []
    for t in times or []:
        m = _re.fullmatch(r"(\d{1,2}):(\d{2})", str(t).strip())
        if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
            out.append(f"{int(m.group(1)):02d}:{m.group(2)}")
    return sorted(set(out))


def update_med_fields(med_id: str, *, times: list[str] | None = None, confirmed: bool | None = None,
                      unit: str | None = None, evidence: str, source_ids: list[int]) -> dict:
    cur = med_history(med_id)[0]
    op = {"name": cur["name"], "dose_amount": cur["dose_amount"], "dose_unit": unit or cur["dose_unit"],
          "times_local": times or cur["times_local"], "effective_from": cur["effective_from"], "evidence": evidence,
          "times_confirmed": confirmed if confirmed is not None else (True if times else cur["times_confirmed"])}
    _, new = set_med(op, source_ids)
    if confirmed is not None and new["times_confirmed"] != confirmed:
        with tx() as c:
            c.execute("UPDATE meds SET times_confirmed = ? WHERE med_id = ? AND version = ?",
                      (1 if confirmed else 0, med_id, new["version"]))
        new = med_history(med_id)[0]
    return new


def stop_med(op: dict, source_ids: list[int]) -> dict | None:
    prev = find_med(op.get("name"))
    if not prev:
        return None
    with tx() as c:
        c.execute("UPDATE meds SET status = 'superseded' WHERE med_id = ? AND version = ?", (prev["med_id"], prev["version"]))
        c.execute(
            "INSERT INTO meds (med_id, version, name, dose_amount, dose_unit, times_local, times_confirmed, effective_from, "
            "status, evidence, source_message_ids, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (prev["med_id"], prev["version"] + 1, prev["name"], prev["dose_amount"], prev["dose_unit"],
             dumps(prev["times_local"]), 0, op["effective_from"], "stopped", op["evidence"], dumps(source_ids),
             clock.iso(clock.now())),
        )
        c.execute("DELETE FROM dose_slots WHERE med_id = ? AND reminded_at IS NULL AND local_date >= ?",
                  (prev["med_id"], op["effective_from"]))
    return prev


# ---------------------------------------------------------------- pending questions


PENDING_TTL_HOURS = {"dose": 6}


def open_pendings() -> list[dict]:
    """Open questions, newest first. Older than their TTL (default 3 h) don't count anymore."""
    from datetime import timedelta
    out = []
    for r in conn().execute("SELECT * FROM pending WHERE resolved_at IS NULL ORDER BY id DESC").fetchall():
        age = clock.now() - datetime.fromisoformat(r["created_at"])
        if age <= timedelta(hours=PENDING_TTL_HOURS.get(r["kind"], 3)):
            out.append({"id": r["id"], "kind": r["kind"], "payload": loads(r["payload"]),
                        "question_message_id": r["question_message_id"], "created_at": r["created_at"]})
    return out


def open_pending() -> dict | None:
    r = conn().execute("SELECT * FROM pending WHERE resolved_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    return {"id": r["id"], "kind": r["kind"], "payload": loads(r["payload"]), "question_message_id": r["question_message_id"],
            "created_at": r["created_at"]} if r else None


def pending_for_message(mid: int) -> dict | None:
    r = conn().execute("SELECT * FROM pending WHERE question_message_id = ? AND resolved_at IS NULL", (mid,)).fetchone()
    return {"id": r["id"], "kind": r["kind"], "payload": loads(r["payload"]), "question_message_id": mid} if r else None


def add_pending(kind: str, payload: dict, question_message_id: int) -> None:
    with tx() as c:
        # A new question replaces an open one of the same kind; a dose reminder never wipes out "what time?".
        if kind == "dose":
            c.execute("UPDATE pending SET resolved_at = ?, resolution = 'superseded' WHERE resolved_at IS NULL "
                      "AND kind = 'dose' AND payload = ?", (clock.iso(clock.now()), dumps(payload)))
        else:
            c.execute("UPDATE pending SET resolved_at = ?, resolution = 'superseded' WHERE resolved_at IS NULL "
                      "AND kind != 'dose'", (clock.iso(clock.now()),))
        c.execute("INSERT INTO pending (kind, payload, question_message_id, created_at) VALUES (?,?,?,?)",
                  (kind, dumps(payload), question_message_id, clock.iso(clock.now())))


def resolve_pending(pid: int, resolution: str) -> bool:
    with tx() as c:
        cur = c.execute("UPDATE pending SET resolved_at = ?, resolution = ? WHERE id = ? AND resolved_at IS NULL",
                        (clock.iso(clock.now()), resolution, pid))
        return cur.rowcount == 1


# ---------------------------------------------------------------- kv


def kv_get(k: str, default=None):
    r = conn().execute("SELECT v FROM kv WHERE k = ?", (k,)).fetchone()
    return loads(r["v"]) if r else default


def kv_set(k: str, v) -> None:
    with tx() as c:
        c.execute("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, dumps(v)))


def local_date(iso_utc: str, tz: str = TZ):
    return datetime.fromisoformat(iso_utc).astimezone(ZoneInfo(tz)).date()


def revert_med(med_id: str, source_ids: list[int], evidence: str, before: int | None = None) -> dict | None:
    """Undo a change to a regimen: version `before` comes back as a new version (None = remove the med)."""
    rows = med_history(med_id)
    if not rows or rows[0]["status"] != "active":
        return None
    cur = rows[0]
    prev = next((r for r in rows if r["version"] == before), None) if before else None
    with tx() as c:
        c.execute("UPDATE meds SET status = 'superseded' WHERE med_id = ? AND version = ?", (med_id, cur["version"]))
        base = prev or cur
        c.execute(
            "INSERT INTO meds (med_id, version, name, dose_amount, dose_unit, times_local, times_confirmed, effective_from, "
            "status, evidence, source_message_ids, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (med_id, cur["version"] + 1, base["name"], base["dose_amount"], base["dose_unit"], dumps(base["times_local"]),
             1 if base["times_confirmed"] else 0, base["effective_from"], "active" if prev else "stopped",
             evidence, dumps(source_ids), clock.iso(clock.now())))
        c.execute("DELETE FROM dose_slots WHERE med_id = ? AND reminded_at IS NULL", (med_id,))
    return cur
