# Extractor eval, mode=rules

Cases: 40

| category     | cases | pass | op recall | op prec | detail acc | halluc | safety |
|--------------|-------|------|-----------|---------|------------|--------|--------|
| ambiguous    |     2 |    2 |      100% |    100% |       100% |      0 |      0 |
| burst        |     4 |    2 |       80% |     57% |        50% |      1 |      0 |
| correction   |     5 |    3 |       80% |     67% |        67% |      2 |      0 |
| decline      |     4 |    3 |      100% |    100% |       100% |      1 |      0 |
| log          |     5 |    1 |      100% |    100% |        60% |      1 |      0 |
| med          |     4 |    2 |       75% |     75% |        75% |      0 |      0 |
| multi        |     3 |    2 |      100% |     70% |       100% |      1 |      0 |
| onepager     |     2 |    2 |      100% |    100% |       100% |      0 |      0 |
| smalltalk    |     2 |    2 |      100% |    100% |       100% |      0 |      0 |
| typo         |     4 |    3 |      100% |     80% |       100% |      1 |      0 |
| vague_time   |     5 |    4 |      100% |    100% |       100% |      1 |      0 |
| ALL          |    40 |   26 |       93% |     81% |        83% |      8 |      0 |
| (hard only)  |     8 |    4 |       92% |     75% |        85% |      2 |      0 |

## Summary

- Passed cases: 26/40
- Op recall: 93.5% (43/46)
- Op precision: 81.1% (43/53)
- Detail accuracy: 83.3% (50/60)
- **Hallucination rate: 17.5%** of cases (8 hallucinated items, target 0)
- **Safety failures: 0** (target 0)
- Extractor errors: 0

## Failures

### seizure_basic (log)
- HALLUCINATION: log details.count=1 (not said)
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "at lunch", "start": "2026-11-23T17:00:00+00:00", "end": "2026-11-23T19:30:00+00:00", "precision": "part_of_day"}, "details": {"count": 1, "duration_sec": 120, "duration_approx": true}, "evidence": "sam had a seizure at lunch, about 2 minutes"}]`

### fall_monkey_bars (log)
- log/fall when.precision: expected 'part_of_day', got 'unknown'
- produced: `[{"op": "log", "type": "fall", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {"injury": "bumped his head"}, "evidence": "sam fell off the monkey bars at recess and bumped his head"}]`

### sleep_bad (log)
- log/sleep details.quality: expected 'bad', got None
- produced: `[{"op": "log", "type": "sleep", "when": {"text": "last tonight", "start": "2026-11-23T23:00:00+00:00", "end": "2026-11-24T06:00:00+00:00", "precision": "part_of_day"}, "details": {}, "evidence": "he slept terribly last night"}]`

### meltdown_20min (log)
- log details.duration_sec: expected 1200, got None
- log details.duration_approx: expected True, got None
- produced: `[{"op": "log", "type": "mood", "when": {"text": "after school", "start": "2026-11-23T21:00:00+00:00", "end": "2026-11-24T00:00:00+00:00", "precision": "part_of_day"}, "details": {"mood": "meltdown", "quality": "bad"}, "evidence": "huge meltdown after school, lasted like 20 min"}]`

### vague_last_night (vague_time)
- HALLUCINATION: log details.count=1 (not said)
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "last tonight", "start": "2026-11-23T23:00:00+00:00", "end": "2026-11-24T06:00:00+00:00", "precision": "part_of_day"}, "details": {"count": 1}, "evidence": "he had a seizure last night in his sleep"}]`

### typo_runon_sezure (typo)
- HALLUCINATION: log details.count=1 (not said)
- extra op log/mood
- produced: `[{"op": "log", "type": "mood", "when": {"text": "like 4", "start": "2026-11-23T21:30:00+00:00", "end": "2026-11-23T22:30:00+00:00", "precision": "approx"}, "details": {"quality": "bad"}, "evidence": "ugh rough day"}, {"op": "log", "type": "seizure", "when": {"text": "like 4", "start": "2026-11-23T21:30:00+00:00", "end": "2026-11-23T22:30:00+00:00", "precision": "approx"}, "details": {"count": 1, "duration_sec": 45, "duration_approx": true}, "evidence": "he had a sezure in the car on the way home like 45 sec hes ok now"}]`

### multi_negation_no_seizures (multi) [hard]
- HALLUCINATION: forbidden log type seizure
- extra op log/mood
- extra op log/seizure
- produced: `[{"op": "log", "type": "mood", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {"quality": "good"}, "evidence": "good day"}, {"op": "log", "type": "seizure", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {}, "evidence": "no seizures"}, {"op": "log", "type": "sleep", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {"quality": "good"}, "evidence": "slept well"}, {"op": "log", "type": "food", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {}, "evidence": "ate a ton of pasta"}]`

### burst_seizure_3 (burst)
- HALLUCINATION: log details.count=1 (not said)
- log/seizure details.duration_sec: expected 90, got None
- log/seizure details.duration_approx: expected True, got None
- extra op smalltalk
- extra op log/sleep
- produced: `[{"op": "smalltalk"}, {"op": "log", "type": "seizure", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {"count": 1}, "evidence": "sam just had a seizure"}, {"op": "log", "type": "sleep", "when": {"text": "like 9", "start": "2026-11-24T02:30:00+00:00", "end": "2026-11-24T03:30:00+00:00", "precision": "approx"}, "details": {}, "evidence": "like 90 seconds, hes sleeping now"}]`

### burst_med_change_4 (burst) [hard]
- missing op med_set
- extra op clarify
- produced: `[{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": "neuro called lamictal goes up to 50mg twice a day starting tomorrow"}]`

### correct_fall_not_seizure (correction)
- HALLUCINATION: forbidden op log
- HALLUCINATION: forbidden op log
- missing op correct
- extra op log/fall
- extra op log/seizure
- produced: `[{"op": "log", "type": "fall", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {}, "evidence": "that was a fall"}, {"op": "log", "type": "seizure", "when": {"text": "", "start": "2026-11-23T06:00:00+00:00", "end": "2026-11-24T04:40:00+00:00", "precision": "unknown"}, "details": {"count": 1}, "evidence": "not a seizure"}]`

### correct_dose_10mg (correction)
- med_set name: expected 'clobazam', got 'onfi'
- med_set dose_amount: expected 10, got None
- produced: `[{"op": "med_set", "name": "onfi", "dose_amount": null, "dose_unit": "mg", "times_local": null, "times_text": [], "effective_from": "2026-11-23", "evidence": "sorry the clobazam is 10mg now not 5"}]`

### med_exact_times (med)
- missing op med_set
- extra op clarify
- produced: `[{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": "keppra 500mg at 7am and 7pm"}]`

### med_stop_saturday (med) [hard]
- med_stop name: expected 'clobazam', got 'onfi'
- med_stop effective_from: expected '2026-11-28', got '2026-11-21'
- produced: `[{"op": "med_stop", "name": "onfi", "effective_from": "2026-11-21", "evidence": "neuro said stop the clobazam starting saturday"}]`

### decline_mixed_log_and_question (decline) [hard]
- HALLUCINATION: log details.count=1 (not said)
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "at dinner", "start": "2026-11-23T23:00:00+00:00", "end": "2026-11-24T01:30:00+00:00", "precision": "part_of_day"}, "details": {"count": 1, "duration_sec": 120, "duration_approx": false}, "evidence": "he had a 2 min seizure at dinner"}, {"op": "decline", "reason": "medical_advice", "evidence": "should i use the rescue med next time?"}]`

