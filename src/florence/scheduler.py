"""Dose reminders that fire on time in Dana's time zone, survive restarts and DST,
and never fire twice.

* A dose slot's key is the *local wall time*: `med_id|2026-11-01|08:00`. On the
  fall-back night 1:30am happens twice, but there is only one key, so one reminder.
* On the spring-forward night 2:30am doesn't exist; it is moved to 3:30am, once.
* Sending is a compare-and-set on `reminded_at IS NULL`: two workers (or a restart
  mid-send) can't both send.
* Nothing lives in memory. After downtime, `tick()` sees what was missed and
  sends one late reminder per slot if it's within LATE_WINDOW, otherwise marks
  the slot as never reminded so the one-pager can say so.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import clock, store
from .db import conn, tx
from .extract import TZ
from .timeparse import local_dt

LATE_WINDOW = timedelta(hours=2)
CHECKIN_AT = (20, 30)   # 8:30pm local, after bedtime routines start
CHECKIN_UNTIL = 23      # don't text a tired parent after 11pm


def slot_key(med_id: str, d: date, hhmm: str) -> str:
    return f"{med_id}|{d.isoformat()}|{hhmm}"


def ensure_slots(now: datetime | None = None, tz: str = TZ) -> int:
    """Create dose slots for yesterday..tomorrow from active, confirmed regimens. Idempotent."""
    now = now or clock.now()
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    created = 0
    for med_id in {m["med_id"] for m in store.med_history()}:
        versions = store.med_history(med_id)  # newest first
        first_created = min(datetime.fromisoformat(v["created_at"]) for v in versions)
        for offset in (-1, 0, 1):
            d = today + timedelta(days=offset)
            # The newest version already in effect that day decides that day's doses.
            m = next((v for v in versions if date.fromisoformat(v["effective_from"]) <= d), None)
            if not m or m["status"] == "stopped" or not m["times_confirmed"]:
                continue
            for hhmm in m["times_local"]:
                h, mi = int(hhmm[:2]), int(hhmm[3:])
                when = local_dt(d, h + mi / 60, zone)
                if when < first_created:
                    continue  # a dose from before she told us about the med: never ask about it
                with tx() as c:
                    cur = c.execute(
                        "INSERT INTO dose_slots (slot_key, med_id, med_version, local_date, local_time, scheduled_utc) "
                        "VALUES (?,?,?,?,?,?) ON CONFLICT(slot_key) DO NOTHING",
                        (slot_key(m["med_id"], d, hhmm), m["med_id"], m["version"], d.isoformat(), hhmm, clock.iso(when)),
                    )
                    created += cur.rowcount
    return created


def tick(now: datetime | None = None) -> list[str]:
    """Send every due reminder exactly once. Returns the slot keys sent."""
    now = now or clock.now()
    ensure_slots(now)
    due = conn().execute(
        "SELECT * FROM dose_slots WHERE reminded_at IS NULL AND status = 'pending' AND scheduled_utc <= ? ORDER BY scheduled_utc",
        (clock.iso(now),),
    ).fetchall()
    sent = []
    for s in due:
        late = now - datetime.fromisoformat(s["scheduled_utc"])
        stale = late > LATE_WINDOW
        with tx() as c:
            claimed = c.execute(
                "UPDATE dose_slots SET reminded_at = ? WHERE slot_key = ? AND reminded_at IS NULL",
                (clock.iso(now) if not stale else "never:" + clock.iso(now), s["slot_key"]),
            ).rowcount == 1
        if not claimed or stale:
            continue
        med = next((m for m in store.med_history(s["med_id"]) if m["version"] == s["med_version"]), None)
        if not med:
            continue
        from .agent import describe_med, fmt_time

        when = fmt_time(s["local_time"])
        body = f"time for sam's {describe_med({**med, 'times_local': []})} ({when})."
        if late > timedelta(minutes=10):
            body = f"sorry this is late: sam's {describe_med({**med, 'times_local': []})} was due at {when}. did he get it?"
        try:
            mid = store.say(body, quick_replies=["gave it", "missed it"], slot_key=s["slot_key"])
        except Exception:
            with tx() as c:  # couldn't send: release the claim so the next tick retries
                c.execute("UPDATE dose_slots SET reminded_at = NULL WHERE slot_key = ?", (s["slot_key"],))
            raise
        with tx() as c:
            c.execute("UPDATE dose_slots SET reminder_message_id = ? WHERE slot_key = ?", (mid, s["slot_key"]))
        store.add_pending("dose", {"slot_key": s["slot_key"]}, mid)
        sent.append(s["slot_key"])
    return sent


def checkin(now: datetime | None = None, tz: str = TZ) -> bool:
    """Ask how the day went, once per local day, only if nothing has been logged today."""
    now = now or clock.now()
    zone = ZoneInfo(tz)
    local = now.astimezone(zone)
    if not ((local.hour, local.minute) >= CHECKIN_AT and local.hour < CHECKIN_UNTIL):
        return False
    today = local.date()
    start, end = local_dt(today, 0, zone), local_dt(today, 24, zone)
    logged_today = conn().execute(
        "SELECT 1 FROM entries WHERE status = 'active' AND type != 'question' AND start_utc >= ? AND start_utc < ? LIMIT 1",
        (clock.iso(start), clock.iso(end))).fetchone()
    with tx() as c:
        claimed = c.execute("INSERT INTO checkins (local_date, sent_at) VALUES (?, ?) ON CONFLICT(local_date) DO NOTHING",
                            (today.isoformat(), clock.iso(now))).rowcount == 1
    if not claimed or logged_today:
        return False
    y0, y1 = local_dt(today - timedelta(days=1), 0, zone), start
    logged_yesterday = conn().execute(
        "SELECT 1 FROM entries WHERE status = 'active' AND type != 'question' AND start_utc >= ? AND start_utc < ? LIMIT 1",
        (clock.iso(y0), clock.iso(y1))).fetchone()
    body = "how was sam's day? tell me anything worth saving: seizures, sleep, meals, mood. or just \"quiet day\"."
    if not logged_yesterday and conn().execute("SELECT 1 FROM entries LIMIT 1").fetchone():
        body += " (nothing got logged yesterday either, so if you remember anything from then, send that too.)"
    mid = store.say(body, quick_replies=["quiet day, no seizures", "rough day"])
    with tx() as c:
        c.execute("UPDATE checkins SET message_id = ? WHERE local_date = ?", (mid, today.isoformat()))
    return True


def dose_summary(since_local: date, until_local: date) -> dict:
    rows = conn().execute(
        "SELECT status, reminded_at FROM dose_slots WHERE local_date >= ? AND local_date <= ?",
        (since_local.isoformat(), until_local.isoformat()),
    ).fetchall()
    out = {"taken": 0, "missed": 0, "no_answer": 0, "total": len(rows)}
    for r in rows:
        if r["status"] == "taken":
            out["taken"] += 1
        elif r["status"] == "missed":
            out["missed"] += 1
        else:
            out["no_answer"] += 1
    return out
