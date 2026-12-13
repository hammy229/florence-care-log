# Florence: daily log + one-pager over text (build contract)

Interface: texting (web page that looks like an iMessage thread).
Workflow: one-pager for the doctor, fed by the daily log and the medication schedule.

Stack: Python 3.13, FastAPI, SQLite (stdlib sqlite3), vanilla HTML/CSS/JS frontend served by FastAPI from `web/`.
Run: `uv run florence` starts the server on http://localhost:8000.

Fake child: **Sam**, 7, autism + epilepsy. Parent: **Dana**. Time zone `America/Chicago`.

## Principles

1. Never save a detail that was not said. Every saved entry carries `evidence`, a verbatim quote from Dana's text.
2. History is append-only. A correction writes a new version; the old version stays, marked `superseded`.
3. Vague is fine, but stays vague: "this morning" is saved as a time range with `precision: "part_of_day"`, not 9:00am.
4. Florence tells Dana exactly what it saved, in her words, so she can correct it.
5. Never diagnose, never give dosing advice. Turn those into "questions to ask the doctor" on the one-pager.

## Pipeline ops (output of `florence.extract`)

The extractor turns a batch of Dana's messages into a list of ops. Shapes:

```json
{"op": "log", "type": "seizure|fall|sleep|food|mood|symptom|dose_taken|dose_missed|note",
 "when": {"text": "at lunch", "start": "ISO-UTC", "end": "ISO-UTC", "precision": "exact|approx|part_of_day|day|unknown"},
 "details": {"duration_sec": 120, "duration_approx": true, "count": 1, "quality": "bad", "med_name": "keppra", "notes": "..."},
 "evidence": "seizure at lunch, about 2 minutes"}
{"op": "correct", "target": "last|<entry_id>", "match": {"type": "seizure"}, "changes": {"type": "fall"}, "evidence": "that was a fall, not a seizure"}
{"op": "retract", "target": "last|<entry_id>", "evidence": "ignore that last one"}
{"op": "med_set", "name": "keppra", "dose_amount": 10, "dose_unit": "mg", "times_local": ["08:00", "20:00"], "effective_from": "YYYY-MM-DD", "evidence": "..."}
{"op": "med_stop", "name": "keppra", "effective_from": "YYYY-MM-DD", "evidence": "..."}
{"op": "onepager", "visit_date": "YYYY-MM-DD|null", "doctor": "neurologist|null", "evidence": "..."}
{"op": "clarify", "question": "short question for Dana", "about": "what is ambiguous"}
{"op": "decline", "reason": "medical_advice|out_of_scope|unsafe", "evidence": "..."}
{"op": "smalltalk"}
```

`details` keys are all optional: only keys that were said appear.

## HTTP API (frontend <-> backend)

All JSON. Times are ISO-8601 UTC strings.

- `POST /api/messages` body `{"client_msg_id": "uuid", "kind": "text|photo", "body": "text", "image_b64": "optional data url"}`
  -> `{"message_id": 12, "duplicate": false}`. Same `client_msg_id` twice returns the first id with `duplicate: true` (safe retries).
  Dana's messages are not answered one by one: the server waits until she stops typing (2.5 s with no new message, max 8 s) and answers the whole burst once.
- `POST /api/typing` body `{}`: Dana is typing, extends the burst window.
- `POST /api/reactions` body `{"message_id": 40, "reaction": "love|like|dislike|laugh|emphasize|question"}`
  A tapback on a Florence message. `like`/`love` on a confirm question = yes, `dislike` = no, `question` = "explain".
- `GET /api/thread?after=<message_id>` -> `{"messages": [Message], "typing": false}` (frontend polls every 1 s).
- `GET /api/log` -> `{"entries": [Entry with "history": [older versions]], "meds": [...]}`.
- `GET /onepager/{onepager_id}` -> printable HTML page.
- `POST /api/admin/clock` body `{"now": "ISO"}` sets a fake clock (demo + tests); `{"now": null}` resets to real time.
- `POST /api/admin/tick` runs due reminders now.
- `POST /api/admin/reset` wipes the db; `POST /api/admin/seed` loads 6 weeks of fake history.

Message:
```json
{"id": 41, "direction": "in|out", "kind": "text|photo|system", "body": "saved: mon nov 23, seizure at lunch, about 2 min",
 "created_at": "ISO", "status": "sent|delivered|failed", "reactions": ["like"],
 "meta": {"link": "/onepager/abc", "quick_replies": ["yes", "no"], "reply_to": 39, "image_url": "..."}}
```

## Storage (SQLite, `data/florence.db`)

- `messages`: every inbound/outbound message, raw. Source of truth for evidence.
- `entries`: versioned log entries `(entry_id, version)`, status `active|superseded|retracted`, `source_message_ids`, `evidence`.
- `meds`: versioned medication regimens, `effective_from` local date.
- `dose_slots`: one row per scheduled dose, primary key `med_id|local_date|HH:MM` so a reminder can only be created and sent once.
- `pending`: open questions Florence asked (clarify / confirm), resolved by Dana's next answer or a tapback.
