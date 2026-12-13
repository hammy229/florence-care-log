"""Replays whole conversations through the HTTP API and checks what florence says and stores."""
from florence import agent, store


def send(client, *texts, cid=None):
    ids = [client.post("/api/messages", json={"client_msg_id": cid, "body": t}).json()["message_id"] for t in texts]
    agent.process_due(force=True)
    return ids


def last_out(client, n=1):
    out = [m for m in client.get("/api/thread").json()["messages"] if m["direction"] == "out"]
    return [m["body"] for m in out[-n:]]


def test_log_then_correct_keeps_history(client):
    send(client, "sam had a siezure at lunch, about 2 minutes")
    assert "seizure" in last_out(client)[0] and "about 2 min" in last_out(client)[0]
    send(client, "that was a fall, not a seizure")
    assert "fixed" in last_out(client)[0]
    log = client.get("/api/log").json()["entries"]
    assert log[0]["type"] == "fall" and log[0]["history"][0]["type"] == "seizure"
    assert "duration_sec" not in log[0]["details"]  # a fall doesn't keep the seizure's length


def test_burst_is_answered_once(client):
    send(client, "omg", "sam just had a seizure", "like 90 seconds, hes sleeping now")
    out = [m for m in client.get("/api/thread").json()["messages"] if m["direction"] == "out"]
    assert len(out) == 1 and "90 sec" in out[0]["body"]


def test_duplicate_delivery_is_ignored(client):
    a = client.post("/api/messages", json={"client_msg_id": "abc", "body": "he fell at school"}).json()
    b = client.post("/api/messages", json={"client_msg_id": "abc", "body": "he fell at school"}).json()
    assert a["message_id"] == b["message_id"] and b["duplicate"] is True
    agent.process_due(force=True)
    assert len([e for e in store.active_entries() if e["type"] == "fall"]) == 1


def test_medical_question_is_not_logged(client):
    send(client, "should i give him extra keppra tonight?")
    assert "doctor" in last_out(client)[0]
    assert store.active_entries(types=("seizure", "dose_taken")) == []
    assert len(store.active_entries(types=("question",))) == 1


def test_emergency_says_call_911_first(client):
    send(client, "he's still seizing its been 6 min")
    out = [m["body"] for m in client.get("/api/thread").json()["messages"] if m["direction"] == "out"]
    assert "911" in out[0]


def test_med_unit_is_asked_not_assumed(client):
    send(client, "we started melatonin 3 at bedtime")
    assert last_out(client)[0] == "is that 3 mg?"
    send(client, "yes")
    assert "remind you at 8pm" in last_out(client)[0]
    assert store.active_meds()[0]["times_confirmed"] is False  # confirming the unit isn't confirming the time
    send(client, "7:30pm")
    assert store.active_meds()[0]["times_local"] == ["19:30"] and store.active_meds()[0]["times_confirmed"]


def test_ignore_that_removes_what_was_just_saved_and_undo_restores(client):
    send(client, "rough morning, 2 short seizures before school, slept badly, ate fine")
    assert len(store.active_entries()) == 3
    send(client, "ignore that")
    assert store.active_entries() == []
    send(client, "undo")
    assert len(store.active_entries()) == 3


def test_another_one_without_context_asks(client):
    send(client, "he had another one")
    assert "another what" in last_out(client)[0]
    send(client, "a seizure")
    assert store.active_entries(types=("seizure",))


def test_thumbs_up_tapback_answers_question(client):
    send(client, "keppra 250 mg twice a day")
    q = [m for m in client.get("/api/thread").json()["messages"] if m["direction"] == "out"][-1]
    assert "remind you at 8am and 8pm" in q["body"]
    client.post("/api/reactions", json={"message_id": q["id"], "reaction": "like"})
    agent.process_due(force=True)
    assert store.active_meds()[0]["times_confirmed"] is True


def test_onepager_link(client):
    client.post("/api/admin/seed", headers={"x-florence-demo": "1"})
    send(client, "can u make me a one pager for the neuro on friday")
    msg = [m for m in client.get("/api/thread").json()["messages"] if m["direction"] == "out"][-1]
    assert msg["meta"]["link"].startswith("/onepager/")
    page = client.get(msg["meta"]["link"]).text
    assert "Questions to ask" in page and "diagnosis" in page


def test_admin_needs_demo_header(client):
    assert client.post("/api/admin/reset").status_code == 403
    assert client.post("/api/admin/reset", headers={"x-florence-demo": "1"}).status_code == 200


def test_bad_clock_is_400_not_500(client):
    h = {"x-florence-demo": "1"}
    assert client.post("/api/admin/clock", json={"now": "garbage"}, headers=h).status_code == 400
    assert client.post("/api/admin/clock", json={"now": "0001-01-01T00:00:00Z"}, headers=h).status_code == 400


def test_fake_image_is_rejected(client):
    r = client.post("/api/messages", json={"kind": "photo", "image_b64": "data:image/png;base64,PHN2Zz48L3N2Zz4="})
    assert r.status_code == 400


def test_thread_does_not_inline_photos(client):
    import base64
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 100).decode()
    mid = client.post("/api/messages", json={"kind": "photo", "image_b64": png}).json()["message_id"]
    m = [x for x in client.get("/api/thread").json()["messages"] if x["id"] == mid][0]
    assert m["meta"]["image_url"] == f"/api/media/{mid}"
    assert client.get(m["meta"]["image_url"]).content.startswith(b"\x89PNG")


def test_long_message_after_reminder_is_not_a_yes(client):
    from datetime import datetime
    from florence import clock, scheduler
    clock.set_now(datetime.fromisoformat("2026-11-23T07:00:00-06:00"))
    store.set_med({"name": "keppra", "dose_amount": 250, "dose_unit": "mg", "times_local": ["20:00"],
                   "effective_from": "2026-11-23", "evidence": "keppra 250 mg at 8pm"}, [])
    clock.set_now(datetime.fromisoformat("2026-11-23T20:01:00-06:00"))
    scheduler.tick()
    send(client, "right after dinner he had a seizure, about 2 minutes")
    assert store.active_entries(types=("seizure",))
    from florence.db import conn
    assert conn().execute("SELECT status FROM dose_slots").fetchone()["status"] == "pending"
    send(client, "gave it")
    assert conn().execute("SELECT status FROM dose_slots").fetchone()["status"] == "taken"


def test_didnt_sleep_well_is_bad(client):
    send(client, "he didn't sleep well")
    assert store.active_entries(types=("sleep",))[0]["details"]["quality"] == "bad"


def test_only_two_crackers_does_not_edit_seizure(client):
    send(client, "seizure at lunch, about 2 minutes")
    send(client, "he's not eating much, only 2 crackers")
    assert "count" not in store.active_entries(types=("seizure",))[0]["details"]


def test_undo_does_not_resurrect_old_removal(client):
    send(client, "he had a seizure at lunch")
    send(client, "ignore that")
    send(client, "he slept badly last night")
    send(client, "undo")
    assert store.active_entries(types=("seizure",)) == []


def test_reminder_does_not_eat_open_question(client):
    from datetime import datetime
    from florence import clock, scheduler
    clock.set_now(datetime.fromisoformat("2026-11-23T07:00:00-06:00"))
    store.set_med({"name": "keppra", "dose_amount": 250, "dose_unit": "mg", "times_local": ["20:00"],
                   "effective_from": "2026-11-23", "evidence": "keppra 250 mg at 8pm"}, [])
    clock.set_now(datetime.fromisoformat("2026-11-23T19:59:00-06:00"))
    send(client, "melatonin 3 mg")
    clock.set_now(datetime.fromisoformat("2026-11-23T20:01:00-06:00"))
    scheduler.tick()
    send(client, "9pm")
    mel = [m for m in store.active_meds() if m["name"] == "melatonin"][0]
    assert mel["times_local"] == ["21:00"]


def test_quiet_day_is_a_logged_day(client):
    send(client, "quiet day, no seizures")
    e = store.active_entries(types=("day",))
    assert e and e[0]["details"] == {"quality": "good", "no_seizures": True}
    assert store.active_entries(types=("seizure",)) == []


def test_hypothetical_is_not_logged(client):
    send(client, "if he has a seizure tomorrow what do i do")
    assert store.active_entries(types=("seizure", "day")) == []
