"""Six weeks of made-up history for Sam, so the one-pager has something to show.
Deterministic (fixed random seed). Every entry still carries a quote, like a real one."""
from __future__ import annotations

import random
from datetime import timedelta
from zoneinfo import ZoneInfo

from . import clock, store
from .db import dumps, tx
from .extract import TZ
from .timeparse import local_dt

SEIZURE_LINES = [
    ("{n} short seizures before school", "before school", 6, 8.5, True),
    ("seizure at lunch, about {m} min", "at lunch", 11, 13.5, False),
    ("had a seizure in the car like {s} sec", "", None, None, False),
    ("{n} seizures this morning, both short", "this morning", 5, 12, True),
    ("staring spell at dinner maybe {s} seconds", "at dinner", 17, 19.5, False),
    ("seizure at bedtime about {m} minutes", "at bedtime", 19, 21.5, False),
]


def seed(days: int = 42) -> dict:
    rnd = random.Random(7)
    zone = ZoneInfo(TZ)
    now = clock.now()
    today = now.astimezone(zone).date()
    start = today - timedelta(days=days - 1)
    change = today - timedelta(days=13)
    n_entries = 0
    skipped_prev = False

    with tx() as c:
        def med(mid, ver, dose, eff, status, ev):
            c.execute("INSERT INTO meds (med_id, version, name, dose_amount, dose_unit, times_local, times_confirmed, "
                      "effective_from, status, evidence, source_message_ids, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (mid, ver, "keppra", dose, "mg", dumps(["08:00", "20:00"]), 1, eff.isoformat(), status, ev, "[]",
                       clock.iso(local_dt(eff, 21, zone))))
        med("m_keppra", 1, 250, start, "superseded", "he takes keppra 250 mg at 8am and 8pm")
        med("m_keppra", 2, 500, change, "active", "neuro bumped keppra to 500 mg, same times, starting today")

        def entry(d, typ, when_text, lo, hi, details, ev):
            nonlocal n_entries
            if lo is None:
                s, e, prec = local_dt(d, 0, zone), local_dt(d, 24, zone), "unknown"
            else:
                s, e, prec = local_dt(d, lo, zone), local_dt(d, hi, zone), "part_of_day"
            eid = store.new_id("e")
            store.insert_entry(c, eid, 1, typ, {"text": when_text, "start": clock.iso(s), "end": clock.iso(e),
                                                 "precision": prec}, details, ev, [])
            n_entries += 1
            return eid

        for i in range(days):
            d = start + timedelta(days=i)
            if d > today:
                break
            if rnd.random() < 0.14 and d not in (today, change):
                skipped_prev = True
                continue  # a day with no log at all, like real life
            rate = 0.75 if d < change else 0.35
            if rnd.random() < rate:
                tmpl, wt, lo, hi, multi = rnd.choice(SEIZURE_LINES)
                n = rnd.choice([2, 2, 3]) if multi else 1
                m = rnd.choice([1, 2, 3])
                s = rnd.choice([20, 30, 45, 60])
                ev = tmpl.format(n=n, m=m, s=s)
                det = {}
                if multi:
                    det["count"] = n
                if "{m}" in tmpl:
                    det.update(duration_sec=m * 60, duration_approx=True)
                if "{s}" in tmpl:
                    det.update(duration_sec=s, duration_approx="like" in tmpl or "maybe" in tmpl)
                if "short" in tmpl:
                    det["descriptors"] = ["short"]
                entry(d, "seizure", wt, lo, hi, det, ev)
            q = rnd.choices(["good", "ok", "bad"], weights=[4, 3, 2 if d < change else 1])[0]
            words = {"good": "slept well", "ok": "slept ok", "bad": "slept badly, up twice"}[q]
            if not skipped_prev:  # "last night" belongs to the day before, which may be a gap day
                entry(d, "sleep", "last night", -6, 6, {"quality": q}, words)
            skipped_prev = False
        # One long one, and one fall that was first logged as a seizure (correction history).
        entry(change - timedelta(days=4), "seizure", "after school", 15, 18, {"duration_sec": 360, "duration_approx": True},
              "long one after school, maybe 6 minutes, used the diastat")
        eid = entry(today - timedelta(days=3), "seizure", "at the park", None, None, {}, "he went down at the park")
        c.execute("UPDATE entries SET status='superseded' WHERE entry_id=?", (eid,))
        d = today - timedelta(days=3)
        store.insert_entry(c, eid, 2, "fall", {"text": "at the park", "start": clock.iso(local_dt(d, 0, zone)),
                                               "end": clock.iso(local_dt(d, 24, zone)), "precision": "unknown"},
                           {"injury": "scraped knee"}, "he went down at the park | correction: that was a fall, not a seizure",
                           [], reason="that was a fall, not a seizure")
        # Dose history for the last 2 weeks: mostly given, two missed, one never answered.
        for i in range(14, 0, -1):
            d = today - timedelta(days=i)
            for hhmm in ("08:00", "20:00"):
                status = "taken"
                if (i, hhmm) in ((9, "20:00"), (4, "08:00")):
                    status = "missed"
                if (i, hhmm) == (2, "20:00"):
                    status = "pending"
                key = f"m_keppra|{d.isoformat()}|{hhmm}"
                when = local_dt(d, int(hhmm[:2]), zone)
                c.execute("INSERT INTO dose_slots (slot_key, med_id, med_version, local_date, local_time, scheduled_utc, "
                          "reminded_at, status, resolved_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(slot_key) DO NOTHING",
                          (key, "m_keppra", 2 if d >= change else 1, d.isoformat(), hhmm, clock.iso(when), clock.iso(when),
                           status, None if status == "pending" else clock.iso(when + timedelta(minutes=12))))
        c.execute("INSERT INTO kv (k, v) VALUES ('told_how_to_fix', 'true') ON CONFLICT(k) DO NOTHING")
    store.say("hi dana. i loaded 6 weeks of sam's history (made-up demo data). text me anytime, like \"sam had a seizure at lunch, about 2 minutes\".")
    return {"entries": n_entries}
