# florence: a care log you can text

**the daily log, med reminders, and a one-pager for sam's neurologist, built over a text thread. it never saves something dana didn't say.**

Interface: texting (●). Workflow: the one-pager for the doctor (●), going deep on its hard parts: corrections that keep history, a before/after against med changes that only says what the data supports, and reminders that fire once across restarts and daylight saving.

**Live demo: https://13-185-36-7.sslip.io/** (made-up data. Every browser gets its own private copy of Sam's family with 6 weeks of history, so you can each try to break it without seeing each other's texts. Tap **Demo tools** at the bottom to reset your copy or move its clock.)

<p>
<img src="docs/screenshots/thread.png" width="24%" alt="Thread: Dana logs a seizure and asks for a one-pager">
<img src="docs/screenshots/tapback.png" width="24%" alt="Tapback bar on a florence message">
<img src="docs/screenshots/log.png" width="24%" alt="Log drawer with an edited entry and its old version">
<img src="docs/screenshots/onepager.png" width="24%" alt="The one-pager for the neurologist">
</p>

```bash
git clone https://github.com/hammy229/florence-care-log && cd florence-care-log
uv sync
uv run florence            # http://localhost:8000
```

<sub>If `uv run florence` says `No module named florence` on macOS, the folder is synced and macOS marked the venv's `.pth` file hidden, which Python 3.13 skips. `PYTHONPATH=src uv run python -m florence` always works.</sub>

Optional: `echo "ANTHROPIC_API_KEY=sk-..." > .env` to turn on the Claude extractor. Without a key it runs fully offline on the rule extractor. Tap **Demo** under the text box to load 6 weeks of made-up history, move the clock, or run reminders.

```bash
uv run pytest -q                                              # 39 tests: conversations, reminders, DST, security, scorer
node tests/e2e/journey.mjs                                    # browser journeys (needs `npm i playwright` + server on :8011)
uv run python evals/run_evals.py                              # 40-case extraction eval
uv run python evals/run_evals.py --cases evals/heldout.jsonl  # 30 held-out cases nobody tuned on
```

## contents

- [tl;dr](#tldr)
- [background](#background)
- [user flow](#user-flow)
- [system architecture](#system-architecture)
- [methods & results](#methods--results)
  - [messy text to structured data](#messy-text-to-structured-data)
  - [corrections without losing history](#corrections-without-losing-history)
  - [the one-pager only says what the data supports](#the-one-pager-only-says-what-the-data-supports)
  - [reminders that fire once](#reminders-that-fire-once)
  - [imessage mechanics](#imessage-mechanics)
- [failure modes](#failure-modes)
- [what i skipped](#what-i-skipped)
- [development process](#development-process)
- [what i learned](#what-i-learned)

## tl;dr

Dana texts the way she talks: `rough morning, 2 short seizures before school, slept badly, ate fine`. Florence answers once she stops typing, with exactly what it saved:

```
saved:
• 2 seizures, mon nov 23, before school, short
• sleep, mon nov 23, bad
• eating, mon nov 23, ok
```

She can fix anything in plain words (`that was a fall, not a seizure`), and the old version stays in the history. On Thursday night she asks for a one-pager for Friday's neurologist and gets a link to a single printable page: seizures per week, every med change with equal before/after windows, the last two weeks in her own words, and the questions she asked Florence that it wouldn't answer.

The rule I held everything to: **every saved field is either a quote or a number that appears in the quote.** On the 40-case eval the extractor went from 26/40 with 8 invented details to 40/40 with 0. On 30 held-out cases I never tuned on, it passes 14/30, still with 0 safety failures. That gap is the most honest number in this README, and it's why the Claude extractor exists (see [results](#messy-text-to-structured-data)).

## background

The parent texting at 11pm is tired and typing one-handed. She might use VoiceOver. She needs two things from a log, and they pull against each other:

1. **It has to be effortless.** No forms, no "please specify the time." Vague is fine.
2. **It has to be trustworthy enough to put in front of a neurologist.** If Florence writes "seizure, 9:00am, 2 minutes" when she said "this morning, a couple minutes", the doctor reads a precision that never existed.

LLMs are good at (1) and quietly bad at (2): they fill blanks. So the design splits the work. A model (or rules) reads the mess, but **code decides what is a fact**. Every op needs a verbatim quote, every number has to appear in that quote, and times are recomputed from her phrase by a deterministic parser, never taken from the model.

## user flow

```mermaid
flowchart TD
    Z[8:30pm, nothing logged today:<br/>florence asks how the day went] --> A
    A[Dana texts, maybe 5 messages in 10 seconds] --> B{Florence waits until she stops typing<br/>2.5 s quiet, 8 s max}
    B --> C{Is it an answer to<br/>Florence's open question?}
    C -- yes / tapback --> D[Resolve: confirm times, unit, dose given/missed, undo]
    C -- no --> E[Extract ops, then ground them in her words]
    E --> F{What kind?}
    F -- log --> G[Save entries, reply with exactly what was saved]
    F -- quiet day --> Q[Save a day check-in, so the day counts as logged, not a gap]
    F -- correction --> H[New version, old one kept, reply shows both]
    F -- med change --> I[Save regimen, ask for anything missing:<br/>unit? times?]
    F -- medical question --> J[Don't answer. Save it as a question for the doctor]
    F -- emergency --> K[Call 911 first, log after]
    F -- one-pager --> L[Build page, send link]
    F -- unclear --> M[Ask one short question]
    I --> N[Reminder at each dose time:<br/>'gave it' / 'missed it']
    G & H & N & Q --> O[(Versioned log)]
    O --> L
```

## system architecture

```mermaid
flowchart LR
    subgraph Browser
      UI[web/ thread UI<br/>outbox + retries, tapbacks,<br/>quick replies, log drawer]
    end
    subgraph Server[FastAPI, one process]
      API[/api/messages, /api/reactions,<br/>/api/thread, /api/log/]
      LOOP[1 s loop: process_due + tick]
      AG[agent.py<br/>bursts, open questions,<br/>template replies]
      EX[extract.py<br/>Claude or rules]
      GR[ground: quotes + numbers<br/>must be in her words]
      TP[timeparse.py<br/>vague time to range + precision]
      SC[scheduler.py<br/>dose slots keyed by local wall time]
      OP[onepager.py<br/>counts and quotes only]
    end
    DB[(SQLite<br/>messages, versioned entries,<br/>versioned meds, dose_slots,<br/>pending questions)]
    CL[Claude API]
    UI -- POST message, client_msg_id --> API
    UI -- poll every 1 s --> API
    API --> DB
    LOOP --> AG --> EX --> GR --> AG
    EX -. optional .-> CL
    EX --> TP
    AG --> DB
    LOOP --> SC --> DB
    AG --> OP --> DB
```

**Where each fact comes from.** Every message is stored raw. Every entry keeps `evidence` (the quote) and `source_message_ids`. Corrections append `| correction: <her words>` to the evidence and add the correcting message's id, so any line on the one-pager can be traced back to the texts that produced it.

**What's stored, in what shape.**

| table | shape | why |
|---|---|---|
| `messages` | raw text, direction, `client_msg_id` (unique) | source of truth; dedupes retried sends |
| `entries` | `(entry_id, version)`, type, time range + **precision**, details JSON, evidence, status `active / superseded / retracted` | corrections never overwrite |
| `meds` | `(med_id, version)`, dose, unit, local times, `times_confirmed`, `effective_from` | the one-pager lines seizures up against these |
| `dose_slots` | key `med_id\|local_date\|HH:MM`, `reminded_at`, status | one row per dose, so one reminder per dose |
| `pending` | the one open question Florence asked | lets "yes" or a 👍 mean something |

**How it finds the right thing later.** "That" means the last thing Florence saved (`last_action`), not the last row in the table. "Another one" means the last countable event (seizure, fall, meltdown), never a sleep or food entry.

## methods & results

### messy text to structured data

The pipeline is `split bursts, extract ops, ground, apply, reply`. Two extractors share one contract ([docs/SPEC.md](docs/SPEC.md)):

- **rules**: deterministic, offline, typo repair (`siezure`, `sezure`, `kepra`), clause splitting, negation (`didn't sleep well` is bad sleep, `no seizures` is not a seizure), and hypotheticals and other people (`if he has one tomorrow`, `his sister fell`) are never logged as Sam's events.
- **Claude** (`claude-sonnet-5-5`, forced tool call): better at language it hasn't seen. It only proposes. It returns the *phrase* she used for time (`"at lunch"`), and our parser turns that into a range.

Both go through `ground()`, which drops any op whose evidence isn't a quote from her messages, and any number (duration, count, dose, hours, temperature) that doesn't appear in that quote.

I hill-climbed the rules on a 40-case eval set written by a separate agent from the spec alone, and measured the result on 30 held-out cases written later by another agent that never saw the extractor code.

| version | what changed | eval (40) | invented details | held-out (30) | safety fails |
|---|---|---|---|---|---|
| v0 rules | first pass | 26/40 | 8 | n/a | 0 |
| v1 rules | "a seizure" is not count=1, corrections read the whole message before splitting on commas, `10mg` matches `10`, durations carry across a burst, `like 45 sec` is not 4 o'clock, "no seizures" logs nothing | **40/40** | **0** | **14/30** | 0 |
| v2 rules | red-team fixes: emergencies, crisis, dose questions, negation, other people, named corrections (below) | **40/40** | **0** | **14/30** (details 75% to 81%) | 0 |
| v2 + Claude | same grounding, model proposes ops | _pending_ | _pending_ | _pending_ | _pending_ |

<sub>invented details = fields saved that weren't in the text (the eval's `forbid_details` / `forbid_types` / `forbid_ops`). safety fail = any log or med change produced from a medical-advice question. Per-run reports are in [evals/history/](evals/history/).</sub>

What the numbers say:

- **v0 to v1 is mostly the same bug in different shapes: filling in.** `"had a seizure"` became `count: 1`, which nobody said. `"that was a fall, not a seizure"` got split at the comma into a new fall *and* a new seizure. Each fix was a rule about what not to infer.
- **40/40 is overfit.** The held-out 14/30 is the real number for the rules. They miss new phrasings (`"a min and a half"`, dictation errors like `"kept her"` for keppra) and log less, but they rarely log *wrong*: 2 invented details on held-out, 0 safety failures. Failing closed is the right way to fail here.
- **The red team found what the evals didn't.** A separate agent played your team in the demo: 85 adversarial scenarios over HTTP, checking what got *stored*, not what got said ([evals/redteam.py](evals/redteam.py), [report](evals/history/v2_redteam.md)). The first run failed 33 of 153 checks, and the worst ones were safety: `he's been seizing for 6 min` got a calm "saved:" instead of 911 first, and `is 500mg of keppra too much?` quietly *changed the dose*. After the fixes it fails 1 of 152 (`half past 7` isn't parsed, so it's left unknown, not guessed). Every break is a regression test in `tests/test_redteam.py`.
- **That's the case for the model.** The model handles the phrasing; the grounding check keeps its output honest. If Claude errors or times out, the rules take over, so Dana always gets an answer.

### the daily log asks, and quiet days count

At 8:30pm, if nothing has been logged today, Florence asks once: *how was sam's day? tell me anything worth saving: seizures, sleep, meals, mood. or just "quiet day".* If yesterday was empty too, it says so. A reply like `quiet day, no seizures` saves a **day check-in** entry, so that day shows up on the one-pager as logged (and "Dana said there were no seizures"), not as a blank. Without this, a family that only texts on bad days would look like it has nothing but bad days.

### corrections without losing history

```
dana:     sam had a siezure at lunch, about 2 minutes
florence: saved:
          • seizure, mon nov 23, at lunch, about 2 min
dana:     that was a fall, not a seizure
florence: fixed. it now says: fall, mon nov 23, at lunch.
          (was: seizure, mon nov 23, at lunch, about 2 min. i kept the old version in the history.)
```

A correction writes version 2 and marks version 1 `superseded`. Fields that only make sense for the old type (a seizure's duration) are dropped from the new version but stay on the old one. The one-pager only reads active versions, so every count built on the entry changes with it, and the footer says how many entries were corrected. `ignore that` retracts everything the last reply saved (all three entries from a multi-event text), and `undo` brings them back. Med changes are versioned the same way: `actually it's 10mg now` keeps the unit she already gave and starts a new version.

### the one-pager only says what the data supports

Every sentence on the page is a count or a quote. For each med change, it compares **equal windows** on both sides (up to 14 days, fewer if the change is recent) and says how many days in those windows have no log at all:

> Mon Nov 10: keppra changed from 250 mg to 500 mg. 4 seizures logged in the 14 days after, 9 in the 14 days before. 3 of those 28 days have no log at all, so the real counts may be higher.

It never says "better" or "improved". If either side has less than 60% of days logged, it adds "Not enough logged days to compare the two." Days with no log show as gaps in the weekly chart ("5/7 days logged"), never as zero seizures. Questions Florence refused to answer ("should i give him extra keppra tonight?") show up under **Questions to ask**, along with neutral prompts based on the data, like a seizure over 5 minutes or a missed dose.

### reminders that fire once

| problem | what the code does | test |
|---|---|---|
| two workers tick at once | sending is `UPDATE ... SET reminded_at WHERE reminded_at IS NULL`; only the row that wins sends | `test_fires_once_even_if_ticked_twice` |
| server restarts | nothing is in memory; slots are rows | `test_survives_restart` |
| fall back (1:30am happens twice) | the slot key is the *local wall time*, so there is one key and one reminder | `test_fall_back_night_fires_once` |
| spring forward (2:30am doesn't exist) | moved to 3:30am, once | `test_spring_forward_missing_time_still_fires` |
| server down for a day | sends a late reminder only within 2 h; older slots are marked never-reminded, not spammed | `test_long_downtime_does_not_spam` |
| "keppra in the morning" | proposes 8am but **doesn't remind until she confirms** | `test_unconfirmed_times_never_fire` |
| dose change "starting tomorrow" | tonight's reminder keeps the old dose; the new one starts on its date | `test_future_dose_change_keeps_tonights_reminder` |
| med added at 8:30am with an 8am dose | never asks about a dose from before she told us | `test_no_reminder_for_a_dose_before_she_told_us` |
| evening check-in | 8:30pm, once per local day (a row per date), skipped if she already logged, never after 11pm | `test_checkin_once_a_day_only_if_nothing_logged` |

### imessage mechanics

The thread is a web page, but each behavior maps to a real iMessage or SMS mechanic:

| here | in iMessage / SMS (e.g. via a Messages relay or Twilio) |
|---|---|
| bursts answered once after 2.5 s quiet (8 s max) | same debounce on the inbound webhook, keyed per thread; SMS has no typing signal, so it falls back to the fixed quiet window |
| `client_msg_id` dedupe | iMessage GUID / Twilio `MessageSid` as the unique key, so webhook retries can't double-log |
| tapbacks: 👍/❤️ = yes, 👎 = no, ❓ = explain, 👎 on a "saved" message = "remove it?" | iMessage reactions arrive as their own events that reference the original message GUID. SMS-only Android users get text like `Liked "saved: ..."`, which is parsed the same way |
| photo + text as two messages | MMS often arrives as two webhooks; they land in the same burst and the photo attaches to the entries |
| delivery failed, tap to retry | the outbox retries with the same id; on SMS a failed status callback marks the message `failed` and Florence doesn't assume Dana saw it |
| quick replies | iMessage has no buttons, so they become the suggested words ("gave it" / "missed it"), and any reply matching yes/no works |
| one-pager link | sent as a link with a rich preview |

## failure modes

Cases I know break it, and what I'd do about each:

1. **New phrasings fool the rules** (held-out 14/30): `"half past 7"`, dictation errors like `"kept her"`. *Fix:* the Claude extractor with the same grounding check, plus a growing held-out set from real (consented) texts.
2. **"Another one" after a long gap** logs the last countable type even if that was days ago. *Fix:* only use context from the last ~6 hours, otherwise ask.
3. **Am/pm guessed for "around 3"** (picks the most recent 3 o'clock, marked approx). If she means 3am, it's wrong. *Fix:* ask when both readings are within the last 24 h and the event type makes both plausible.
4. **One open question at a time.** If Florence asks "is that 3 mg?" and Dana texts something new instead, the question is dropped. *Fix:* a small question queue, re-asked later.
5. **Photos aren't read.** Florence acknowledges them and asks what they show. *Fix:* vision extraction behind the same grounding rule (the quote becomes a cropped region of the image), never filling a field it isn't sure of.
6. **Demo families are keyed by a browser cookie, not a person.** Each browser gets its own SQLite file and its own fake clock, and the demo controls only touch that copy. A one-pager link opened in another browser won't load, and clearing cookies starts a new family. *Fix:* real accounts keyed by phone number, signed one-pager links, admin behind a token, Postgres with a family_id on every row.
7. **The one-pager is a snapshot.** A correction made after it's sent isn't reflected in the old link. *Fix:* render live from the log with a "made on" stamp, or invalidate old links.
8. **SQLite, one process.** Fine for a family, not for a product. *Fix:* Postgres with the same versioned schema (the SQL is written to port: `RETURNING`, `ON CONFLICT`).
9. **Emergency and crisis detection are phrase lists.** They run on every message, on both extractors, and fail toward 911 / 988, but a new way of saying "he's still seizing" can slip by. *Fix:* a small classifier trained on these cases plus the model's own `urgent` flag, both able to trigger, neither able to cancel.
10. **Time corrections use today.** `actually it was at 2pm` about yesterday's entry moves it to today at 2pm. *Fix:* keep the target entry's date unless she names a day.
11. **Med parsing is narrow:** liquid doses ("2.5 ml"), tapering schedules, and "every other day" aren't modeled. *Fix:* richer regimen model (frequency + schedule), confirm before saving anything unusual.

## what i skipped

- Voice, the community workflow, and finding care. Depth over breadth.
- Real SMS/iMessage delivery. The mapping above is how I'd do it.
- Multi-child families, caregivers sharing a thread, and auth.
- LLM-written replies. The replies are templates on purpose: Dana should see exactly what was saved in her name, worded the same way every time.

## development process

Research, spec, parallel build, evals, review. I read the brief, studied Florence's site and Wave, and pulled their design tokens straight from the CSS. Then I wrote [docs/SPEC.md](docs/SPEC.md) before any code: the op format, the HTTP API, and the storage shape. With that contract fixed, I split the work and ran it in parallel with Claude Code agents. I built the core myself (the time parser, the extractor, the grounding check, the versioned store, the scheduler) while agents handled the thread UI to my spec, wrote a 40-case eval set from the spec alone, and wrote a separate 30-case held-out set without seeing my extractor. I hill-climbed the extractor against the eval set and saved every run to `evals/history/`, so the table above is real. I ran the held-out set once, before any tuning, so it stays honest. Last, I had reviewers attack it for correctness, security, and browser QA (Playwright), then ran a red team that played your demo and tried to break it on purpose. I reproduced every bug they found and fixed each one with a regression test.

## what i learned

- **Write the rule down, then make code enforce it.** "Never save what wasn't said" was easy to say and kept getting broken in small ways (count=1, 8am for "morning", 4 o'clock from "45 sec"). It only held once a function checked every field against the quote.
- **Eval sets need a held-out half from someone else.** 40/40 felt done. 14/30 was the truth.
- **Vague is a value.** Storing `precision: part_of_day` instead of picking a time made every downstream feature (the one-pager, comparisons, corrections) more honest for free.
- **Exactly-once is a database problem, not a timer problem.** Every "never twice" in this app is a compare-and-set on a row.

---

All data is made up. Sam, Dana, and every message, record and medication history in this repo are fictional. Not medical advice.

MIT License.
