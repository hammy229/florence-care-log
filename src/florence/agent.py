"""The conversation loop: bursts in, one calm reply out.

Replies are templates, not generated text, on purpose: Dana should see exactly
what was saved in her name, in the same words every time.
"""
from __future__ import annotations

import logging
import re
import time as _time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import clock, store
from .db import conn, loads, tx
from .extract import TZ, _event_types, _med_times, extract, normalize

log = logging.getLogger(__name__)

QUIET_SECONDS = 2.5   # answer once she stops typing...
MAX_WAIT_SECONDS = 8  # ...but never make her wait longer than this

RE_YES = re.compile(r"^\W*(yes|yep|yeah|yea|ya|y|ok|okay|k|sure|correct|right|that'?s right|sounds good|perfect|do it|please|gave it|given|done|took it|he took it|she took it)\b")
RE_NO = re.compile(r"^\W*(no|nope|nah|n|wrong|not right|don'?t|missed it|missed|skipped|forgot|didn'?t)\b")
RE_UNDO = re.compile(r"^\W*(undo|put it back|bring it back|restore)\W*$")
TYPE_LABEL = {"seizure": "seizure", "fall": "fall", "sleep": "sleep", "food": "eating", "mood": "mood",
              "symptom": "symptom", "dose_taken": "dose given", "dose_missed": "dose missed", "note": "note",
              "question": "question for the doctor", "day": "day check-in"}


# ---------------------------------------------------------------- formatting


def fmt_day(iso_utc: str | None) -> str:
    if not iso_utc:
        return "today"
    d = datetime.fromisoformat(iso_utc).astimezone(ZoneInfo(TZ))
    return d.strftime("%a %b ") + str(d.day)


def fmt_secs(s: int, approx: bool) -> str:
    if s < 120 and s % 60:
        txt = f"{s} sec"
    elif s % 60 == 0:
        txt = f"{s // 60} min"
    else:
        txt = f"{s / 60:.1f}".rstrip("0").rstrip(".") + " min"
    return ("about " if approx else "") + txt


def fmt_time(hhmm: str) -> str:
    h, m = int(hhmm[:2]), int(hhmm[3:])
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}{':' + f'{m:02d}' if m else ''}{suffix}"


def describe(e: dict) -> str:
    """One line, Dana's terms: 'seizure, mon nov 23 at lunch, about 2 min'."""
    d = e.get("details") or {}
    w = e.get("when") or {}
    label = TYPE_LABEL.get(e["type"], e["type"])
    if d.get("count", 1) > 1:
        label = f'{d["count"]} {label}s'
    when = fmt_day(w.get("start")).lower()
    if w.get("text") and w["text"] not in ("today", "tdy"):
        when += f', {w["text"]}'
    elif w.get("precision") == "unknown":
        when += " (no time given)"
    bits = [label, when]
    if "duration_sec" in d:
        bits.append(fmt_secs(d["duration_sec"], d.get("duration_approx", False)))
    elif "duration_text" in d:
        bits.append(d["duration_text"])
    if d.get("no_seizures"):
        bits.append("no seizures")
    for k in ("quality", "mood", "symptom", "injury", "med_name"):
        if d.get(k) and not (k == "quality" and d.get("mood")):
            bits.append(f"{d[k]}" if k != "quality" else f"{d[k]}")
    if d.get("descriptors"):
        bits.append(", ".join(d["descriptors"]))
    if d.get("rescue_med"):
        bits.append(f'rescue med: {d["rescue_med"]}')
    return ", ".join(bits)


def describe_med(m: dict) -> str:
    dose = ""
    if m.get("dose_amount") is not None:
        amt = m["dose_amount"]
        amt = int(amt) if float(amt).is_integer() else amt
        dose = f" {amt}{' ' + m['dose_unit'] if m.get('dose_unit') else ''}"
    times = " and ".join(fmt_time(t) for t in m.get("times_local") or [])
    return f"{m['name']}{dose}" + (f", {times}" if times else "")


# ---------------------------------------------------------------- burst processing


def process_due(force: bool = False) -> bool:
    """Answer any burst that is finished. Safe to call from every poll and from many workers at once."""
    did = False
    rows = conn().execute("SELECT * FROM messages WHERE direction = 'in' AND processed = 0 ORDER BY id").fetchall()
    if rows:
        walls = [(loads(r["meta"]) or {}).get("_wall", 0) for r in rows]
        typing = store.kv_get("typing_at", 0) or 0
        now = _time.time()
        quiet = now - max(max(walls), typing) >= QUIET_SECONDS
        waited = now - min(walls) >= MAX_WAIT_SECONDS
        if force or quiet or waited:
            with tx() as c:  # re-read and claim under one lock, so two workers can't split a burst
                rows = c.execute("SELECT * FROM messages WHERE direction = 'in' AND processed = 0 ORDER BY id").fetchall()
                ids = [r["id"] for r in rows]
                if ids:
                    c.execute(f"UPDATE messages SET processed = 1 WHERE id IN ({','.join('?' * len(ids))})", ids)
            if ids:
                try:
                    handle_burst([store.message_row(r) for r in rows])
                except Exception:
                    log.exception("burst failed")
                    store.say("sorry, something went wrong on my side and i didn't save that. can you send it again?")
                did = True
    reacts = conn().execute("SELECT * FROM reactions WHERE processed = 0 ORDER BY id").fetchall()
    for r in reacts:
        with tx() as c:
            if c.execute("UPDATE reactions SET processed = 1 WHERE id = ? AND processed = 0", (r["id"],)).rowcount != 1:
                continue
        handle_reaction(r["message_id"], r["reaction"])
        did = True
    return did


def is_busy() -> bool:
    return conn().execute("SELECT 1 FROM messages WHERE direction = 'in' AND processed = 0 LIMIT 1").fetchone() is not None


def handle_burst(msgs: list[dict]) -> None:
    now = clock.now()
    texts = [m["body"] for m in msgs if m["body"].strip()]
    ids = [m["id"] for m in msgs]
    photos = [m for m in msgs if m["kind"] == "photo"]

    if photos and not texts:
        store.say("got the photo. i can't read photos yet, so tell me what it shows and i'll save it with it.")
        return

    # 1. Is this an answer to something florence just asked?
    if len(texts) == 1 and answer_doses(texts[0]):
        return
    if len(texts) == 1 and is_short_answer(texts[0]):
        for pending in store.open_pendings():
            if resolve_with_text(pending, texts[0], ids):
                return
    if len(texts) == 1 and RE_UNDO.match(texts[0].lower()):
        if not undo_last(ids):
            store.say("there's nothing for me to undo.")
        return

    doses = [p for p in store.open_pendings() if p["kind"] == "dose"]
    if len(texts) > 1 and len(doses) == 1:
        rest = [t for t in texts if not re.fullmatch(r"\W*(?:yes\W+)?(?:i |we )?(?:gave(?: it| him| her)?|given|took(?: it)?|taken|he had it|she had it)\W*", normalize(t).strip())]
        if len(rest) < len(texts):
            _resolve_dose(doses[0], "taken", texts[0])
            texts = rest
    # 2. Extract and apply.
    recent = store.recent_context(5)
    ops, dropped = extract(texts, now, TZ, recent, return_dropped=True)
    if dropped:
        log.info("grounding dropped %s", dropped)
    apply_ops(ops, ids, texts, photo=bool(photos))


def apply_ops(ops: list[dict], ids: list[int], texts: list[str], photo: bool = False) -> None:
    saved: list[dict] = []
    lines: list[str] = []
    follow_up: tuple | None = None  # (question, kind, payload, quick_replies)
    link = None

    for op in sorted(ops, key=lambda o: 0 if (o["op"] == "decline" and o.get("urgent")) or o["op"] == "support" else 1):
        kind = op["op"]
        if kind == "decline" and op.get("urgent"):
            store.say("if he's still seizing, or not breathing normally, call 911 now and follow his seizure action plan. "
                      "i'll be here after. text me what happened and i'll log it.")
        elif kind == "support":
            store.say("i'm so sorry. that is a lot to carry, and you shouldn't have to carry it alone. "
                      "if you're thinking about hurting yourself or not being here, please call or text 988 right now "
                      "(suicide & crisis lifeline, free, 24/7). if you're in danger, call 911. "
                      "this part stays between us, it's not going on sam's log.")
        elif kind == "query":
            lines.append(answer_query(op))
        elif kind == "log":
            e = store.add_entry(op, ids)
            saved.append(e)
        elif kind == "correct":
            res = store.correct_entry(op, ids)
            if res:
                old, new = res
                store.kv_set("last_action", {"kind": "entries", "entry_ids": [new["entry_id"]]})
                lines.append(f"fixed. it now says: {describe(new)}.\n(was: {describe(old)}. i kept the old version in the history.)")
            else:
                follow_up = ("which entry should i change? tell me the day and what happened.", "clarify",
                             {"about": " ".join(texts)}, None)
        elif kind == "retract":
            last = store.kv_get("last_action") or {}
            if op.get("target", "last") == "last" and last.get("kind") == "med":
                old = store.revert_med(last["med_id"], ids, op.get("evidence", ""), last.get("before"))
                if old:
                    what = "the change to " + old["name"] if last.get("before") else old["name"]
                    lines.append(f"removed {what}. if that was a mistake, just tell me the med again.")
                    store.resolve_pending(store.open_pending()["id"], "cancelled") if store.open_pending() else None
                    store.kv_set("last_action", {})
                    continue
            targets = last.get("entry_ids") if op.get("target", "last") == "last" and last.get("kind") == "entries" else None
            gone = [store.retract_entry({"target": t, "evidence": op.get("evidence")}, ids) for t in targets] if targets \
                else [store.retract_entry(op, ids)]
            gone = [g for g in gone if g]
            if gone:
                lines.append("removed:\n" + "\n".join(f"• {describe(g)}" for g in gone) + "\ntext undo if that was a mistake.")
                store.kv_set("last_action", {"kind": "retracted", "entry_ids": [g["entry_id"] for g in gone]})
            else:
                lines.append("there's nothing recent to remove.")
        elif kind == "med_set":
            try:
                prev, new = store.set_med(op, ids)
            except LookupError:
                follow_up = ("which medication is that for?", "clarify", {"about": op["evidence"]}, None)
                continue
            eff = datetime.fromisoformat(new["effective_from"]).strftime("%a %b ").lower() + str(int(new["effective_from"][-2:]))
            if prev:
                lines.append(f"updated {new['name']}: {describe_med(prev)} -> {describe_med(new)}, from {eff}.")
            else:
                lines.append(f"saved: {describe_med(new)}, from {eff}.")
            store.kv_set("last_action", {"kind": "med", "med_id": new["med_id"], "before": prev["version"] if prev else None})
            follow_up = follow_up or med_follow_up(new)
        elif kind == "med_stop":
            prev = store.stop_med(op, ids)
            if prev:
                lines.append(f"got it: {prev['name']} stops {op['effective_from']}. i won't remind you about it after that.")
            else:
                lines.append(f"i don't have {op.get('name')} on sam's list, so there's nothing to stop.")
        elif kind == "onepager":
            from .onepager import build_onepager
            pid, summary = build_onepager(op.get("visit_date"), op.get("doctor"))
            link = f"/onepager/{pid}"
            lines.append(summary)
        elif kind == "decline" and op.get("reason") == "medical_advice":
            q = store.add_entry({"type": "question", "when": {"text": "", "start": clock.iso(clock.now()),
                                                               "end": clock.iso(clock.now()), "precision": "exact"},
                                 "details": {}, "evidence": op["evidence"]}, ids)
            lines.append("that's a question for sam's doctor, so i won't guess. if it feels urgent, call the neurologist's "
                         f"after-hours line. i added it to the questions for his next visit: \"{q['evidence']}\"")
        elif kind == "decline":
            lines.append("that's not something i can do. i can log what happened, track meds, and make a one-pager for his doctor.")
        elif kind == "clarify":
            follow_up = follow_up or (op["question"], "clarify", {"about": op.get("about", " ".join(texts))}, None)

    if saved:
        store.kv_set("last_action", {"kind": "entries", "entry_ids": [e["entry_id"] for e in saved]})
        head = "saved:"
        body = "\n".join(f"• {describe(e)}" for e in saved)
        if photo:
            body += "\n(photo attached)"
        lines.insert(0, f"{head}\n{body}")
        if any(e["type"] == "day" and e["details"].get("quality") == "bad" for e in saved) and len(saved) == 1:
            lines.append("sorry it was a hard one. if anything happened you want on his record (seizures, sleep, meals), just tell me.")
        if not store.kv_get("told_how_to_fix"):
            lines.append("if anything's wrong, just tell me, like \"that was a fall, not a seizure\".")
            store.kv_set("told_how_to_fix", True)
    if not lines and not follow_up:
        if any(o["op"] == "smalltalk" for o in ops):
            lines.append("anytime. i'm here.")
        else:
            return
    if lines:
        meta = {"link": link} if link else {}
        if saved:
            meta["entry_ids"] = [e["entry_id"] for e in saved]
        store.say("\n\n".join(lines), **meta)
    if follow_up:
        q, kind, payload, quick = follow_up
        mid = store.say(q, quick_replies=quick)
        store.add_pending(kind, payload, mid)


def answer_query(op: dict) -> str:
    """'how many seizures this week?' -> counts from the log, never a guess."""
    now = clock.now()
    zone = ZoneInfo(TZ)
    if op["days"] == 1:
        cut = datetime.combine(now.astimezone(zone).date(), datetime.min.time(), zone)
    else:
        cut = now - timedelta(days=op["days"])
    typ = op["type"]
    rows = [e for e in store.active_entries(types=(typ,)) if datetime.fromisoformat(e["when"]["start"]) >= cut]
    n = sum(int(e["details"].get("count") or 1) for e in rows) if typ in ("seizure", "fall") else len(rows)
    noun = (typ if n == 1 else typ + "s") if typ in ("seizure", "fall", "symptom") else f"{typ} entr{'y' if n == 1 else 'ies'}"
    out = f"{n} {noun} logged {op['label']}."
    if rows:
        latest = max(rows, key=lambda e: e["when"]["start"])
        out += f" most recent: {describe(latest)}."
    return out + " that's only what you've told me, so days with no texts aren't counted."


def med_follow_up(m: dict) -> tuple | None:
    if m.get("dose_amount") is None:
        return (f"what dose of {m['name']} is it?", "ask_dose", {"med_id": m["med_id"]}, None)
    if not m.get("dose_unit"):
        amt = m["dose_amount"]
        amt = int(amt) if float(amt).is_integer() else amt
        return (f"is that {amt} mg?", "confirm_unit", {"med_id": m["med_id"], "guess": "mg"}, ["yes", "no"])
    if m.get("times_local") and not m.get("times_confirmed"):
        times = " and ".join(fmt_time(t) for t in m["times_local"])
        return (f"i'll remind you at {times}. is that right, or tell me the times.", "confirm_med_times",
                {"med_id": m["med_id"]}, ["yes", "change times"])
    if not m.get("times_local"):
        return (f"what time does sam take {m['name']}? like \"8am and 8pm\".", "ask_med_times", {"med_id": m["med_id"]}, None)
    return None


# ---------------------------------------------------------------- answers to questions


def is_short_answer(text: str) -> bool:
    """'yes', 'gave it', '7:30pm', 'a seizure'. Anything longer is a new message, not an answer:
    'right after dinner he had a seizure' must never mark a dose as given."""
    return len(normalize(text).split()) <= 4


def resolve_with_text(p: dict, text: str, ids: list[int]) -> bool:
    t = normalize(text).strip()
    kind, pl = p["kind"], p["payload"]
    if not is_short_answer(t):
        return False
    yes, no = bool(RE_YES.match(t)), bool(RE_NO.match(t))

    if kind in ("confirm_med_times", "ask_med_times"):
        exact, _ = _med_times(t)
        if exact:
            store.resolve_pending(p["id"], "times")
            m = store.update_med_fields(pl["med_id"], times=exact, confirmed=True, evidence=text, source_ids=ids)
            store.say(f"done. i'll remind you at {' and '.join(fmt_time(x) for x in m['times_local'])}.")
            return True
        if kind == "confirm_med_times" and yes:
            store.resolve_pending(p["id"], "yes")
            m = store.update_med_fields(pl["med_id"], confirmed=True, evidence=text, source_ids=ids)
            store.say(f"done. i'll remind you at {' and '.join(fmt_time(x) for x in m['times_local'])}.")
            return True
        if no or "change" in t:
            store.resolve_pending(p["id"], "no")
            mid = store.say("what times? like \"7am and 7:30pm\".")
            store.add_pending("ask_med_times", pl, mid)
            return True
        return False
    if kind == "confirm_unit":
        unit = re.search(r"\b(mg|ml|mcg|units?|tablets?|pills?)\b", t)
        if yes or unit:
            store.resolve_pending(p["id"], "yes")
            m = store.update_med_fields(pl["med_id"], unit=unit.group(1) if unit else pl["guess"], evidence=text, source_ids=ids)
            store.say(f"thanks. {describe_med(m)}.")
            nxt = med_follow_up(m)
            if nxt:
                mid = store.say(nxt[0], quick_replies=nxt[3])
                store.add_pending(nxt[1], nxt[2], mid)
            return True
        if no:
            store.resolve_pending(p["id"], "no")
            mid = store.say("what's the unit? mg, ml, tablets?")
            store.add_pending("confirm_unit", {**pl, "guess": None}, mid)
            return True
        return False
    if kind == "ask_dose":
        m = re.search(r"(\d+(?:\.\d+)?)\s*(mg|ml|mcg)?", t)
        if m:
            store.resolve_pending(p["id"], "dose")
            cur = store.med_history(pl["med_id"])[0]
            _, new = store.set_med({"name": cur["name"], "dose_amount": float(m.group(1)), "dose_unit": m.group(2),
                                    "times_local": cur["times_local"] if cur["times_confirmed"] else None,
                                    "times_text": [] , "effective_from": cur["effective_from"], "evidence": text}, ids)
            store.say(f"thanks. {describe_med(new)}.")
            nxt = med_follow_up(new)
            if nxt:
                mid = store.say(nxt[0], quick_replies=nxt[3])
                store.add_pending(nxt[1], nxt[2], mid)
            return True
        return False
    if kind == "dose":
        if yes or re.fullmatch(r"\W*(?:i |we )?(?:gave(?: it| him| her)?|given|took(?: it)?|taken|he had it|she had it)\W*", t):
            return _resolve_dose(p, "taken", text)
        if no:
            return _resolve_dose(p, "missed", text)
        return False
    if kind == "undo" and (yes or RE_UNDO.match(t)):
        store.resolve_pending(p["id"], "yes")
        return undo_last(ids)
    if kind == "confirm_retract":
        if yes:
            store.resolve_pending(p["id"], "yes")
            gone = [store.retract_entry({"target": eid, "evidence": text}, ids) for eid in pl["entry_ids"]]
            gone = [g for g in gone if g]
            store.say("removed:\n" + "\n".join(f"• {describe(g)}" for g in gone) + "\ntext undo if that was a mistake."
                      if gone else "that's already gone.")
            return True
        if no:
            store.resolve_pending(p["id"], "no")
            store.say("ok, i left it as is. tell me what's wrong and i'll fix it.")
            return True
        return False
    if kind == "clarify":
        if len(t.split()) <= 6 and not RE_YES.match(t):
            store.resolve_pending(p["id"], "answered")
            ops, _ = extract([f"{pl['about']} {text}"], clock.now(), TZ, store.recent_context(5), return_dropped=True)
            if all(o["op"] == "clarify" for o in ops):
                return False
            for o in ops:  # keep her original words as the quote
                if "evidence" in o:
                    o["evidence"] = f"{pl['about']} {text}"
            apply_ops(ops, ids, [pl["about"], text])
            return True
        return False
    return False


def _slot_med(p: dict) -> str:
    try:
        return store.med_history(p["payload"]["slot_key"].split("|")[0])[0]["name"]
    except (LookupError, IndexError, KeyError):
        return "the dose"


def answer_doses(text: str) -> bool:
    """Dose answers that the short-answer path can't settle alone: two reminders open at once,
    or a longer yes like "yes he took it with breakfast"."""
    t = normalize(text).strip()
    doses = [p for p in store.open_pendings() if p["kind"] == "dose"]
    if not doses or len(t.split()) > 8:
        return False
    if len(doses) == 1 and is_short_answer(t):
        return False  # the usual path handles it
    if any(x in _event_types(t) for x in ("seizure", "fall", "symptom", "mood")):
        return False
    yes = bool(RE_YES.match(t)) or bool(re.match(r"^\W*(?:i |we |he |she )?(?:gave|given|took|taken|had)\b", t))
    no = bool(RE_NO.match(t)) or bool(re.search(r"\b(missed|forgot|didn'?t (?:take|get|give))\b", t))
    named = [p for p in doses if _slot_med(p).lower() in t]
    if re.search(r"\b(both|all of them|all|everything)\b", t):
        named = doses
    if not (yes or no or named):
        return False
    if not named:
        if len(doses) == 1:
            named = doses
        else:
            store.say(f"which one? {' or '.join(_slot_med(p) for p in doses)}. you can say \"both\".")
            return True
    for p in named:
        _resolve_dose(p, "missed" if no and not yes else "taken", text)
    return True


def _resolve_dose(p: dict, status: str, text: str) -> bool:
    slot = p["payload"]["slot_key"]
    with tx() as c:
        cur = c.execute("UPDATE dose_slots SET status = ?, resolved_at = ? WHERE slot_key = ? AND status = 'pending'",
                        (status, clock.iso(clock.now()), slot))
    store.resolve_pending(p["id"], status)
    if cur.rowcount != 1:
        store.say("i already have that dose marked.")
    elif status == "taken":
        store.say(f"marked {_slot_med(p)} as given. thank you.")
    else:
        store.say(f"marked {_slot_med(p)} as missed. i'll show it on his one-pager so the doctor sees it. don't double up unless his doctor said to.")
    return True


def undo_last(ids: list[int]) -> bool:
    last = store.kv_get("last_action") or {}
    eids = last["entry_ids"] if last.get("kind") == "retracted" else []
    back = [e for e in (store.restore_entry(eid, ids) for eid in eids) if e]
    if not back:
        return False
    store.kv_set("last_action", {"kind": "entries", "entry_ids": [e["entry_id"] for e in back]})
    store.say("put it back:\n" + "\n".join(f"• {describe(e)}" for e in back))
    return True


# ---------------------------------------------------------------- tapbacks


def handle_reaction(message_id: int, reaction: str) -> None:
    """iMessage tapbacks. 👍/❤️ = yes, 👎 = no, ❓ = explain. 😂 / ‼️ need no answer."""
    msg = store.get_message(message_id)
    if not msg or msg["direction"] != "out":
        return
    p = store.pending_for_message(message_id)
    if p:
        if reaction in ("like", "love"):
            resolve_with_text(p, "yes", [])
        elif reaction == "dislike":
            resolve_with_text(p, "no", [])
        elif reaction == "question":
            store.say("you can answer with yes or no, or just type it out.")
        return
    slot = (msg.get("meta") or {}).get("slot_key")
    if slot and reaction in ("like", "love", "dislike"):
        _resolve_dose({"id": -1, "payload": {"slot_key": slot}}, "taken" if reaction != "dislike" else "missed", "")
        return
    entry_ids = (msg.get("meta") or {}).get("entry_ids")
    if reaction == "dislike" and entry_ids:
        mid = store.say("want me to remove what i saved there?", quick_replies=["yes, remove it", "no, keep it"])
        store.add_pending("confirm_retract", {"entry_ids": entry_ids}, mid)
    elif reaction == "question" and entry_ids:
        store.say("that's what i saved from your message, word for word where i could. tell me if any of it is wrong.")
