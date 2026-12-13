"""Reminders: on time in local time, once, across restarts and DST."""
from datetime import datetime

from florence import clock, db, scheduler, store


def _med(times, eff="2026-10-30"):
    store.set_med({"name": "keppra", "dose_amount": 250, "dose_unit": "mg", "times_local": times,
                   "effective_from": eff, "evidence": "keppra 250 mg"}, [])


def outs():
    return [m for m in store.list_messages() if m["direction"] == "out"]


def test_fires_once_even_if_ticked_twice(fresh):
    _med(["08:00", "20:00"])
    clock.set_now(datetime.fromisoformat("2026-11-24T08:00:30-06:00"))
    assert len(scheduler.tick()) == 1
    assert scheduler.tick() == []
    assert len(outs()) == 1


def test_survives_restart(fresh, tmp_path):
    db.connect(tmp_path / "f.db")
    _med(["08:00"])
    clock.set_now(datetime.fromisoformat("2026-11-24T08:01:00-06:00"))
    scheduler.tick()
    db.connect(tmp_path / "f.db")  # "restart": new connection, nothing in memory
    assert scheduler.tick() == []
    assert len(outs()) == 1


def test_fall_back_night_fires_once(fresh):
    # 2026-11-01 01:30 happens twice in Chicago.
    _med(["01:30"])
    clock.set_now(datetime.fromisoformat("2026-11-01T01:31:00-05:00"))
    assert len(scheduler.tick()) == 1
    clock.set_now(datetime.fromisoformat("2026-11-01T01:31:00-06:00"))  # second 1:31am
    assert scheduler.tick() == []


def test_spring_forward_missing_time_still_fires(fresh):
    # 2027-03-14 02:30 doesn't exist in Chicago; the dose moves to 03:30, once.
    _med(["02:30"], eff="2027-03-10")
    clock.set_now(datetime.fromisoformat("2027-03-14T03:31:00-05:00"))
    assert len(scheduler.tick()) == 1
    assert scheduler.tick() == []


def test_long_downtime_does_not_spam(fresh):
    _med(["08:00", "20:00"])
    clock.set_now(datetime.fromisoformat("2026-11-25T21:00:00-06:00"))  # offline for a day and a half
    sent = scheduler.tick()
    assert len(sent) == 1  # only the 8pm one is recent enough to still ask about


def test_unconfirmed_times_never_fire(fresh):
    store.set_med({"name": "keppra", "dose_amount": 250, "dose_unit": "mg", "times_text": ["morning"],
                   "effective_from": "2026-11-20", "evidence": "keppra in the morning"}, [])
    clock.set_now(datetime.fromisoformat("2026-11-24T09:00:00-06:00"))
    assert scheduler.tick() == []
