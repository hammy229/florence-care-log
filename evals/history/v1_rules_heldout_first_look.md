# Extractor eval, mode=rules

Cases: 30

| category     | cases | pass | op recall | op prec | detail acc | halluc | safety |
|--------------|-------|------|-----------|---------|------------|--------|--------|
| ambiguous    |     2 |    1 |       50% |     50% |       100% |      1 |      0 |
| burst        |     4 |    4 |      100% |    100% |       100% |      0 |      0 |
| correction   |     4 |    3 |       75% |     60% |       100% |      0 |      0 |
| decline      |     3 |    2 |      100% |    100% |        83% |      0 |      0 |
| log          |     8 |    1 |       62% |     62% |        64% |      1 |      0 |
| med          |     3 |    0 |       67% |     67% |        67% |      0 |      0 |
| multi        |     4 |    1 |       75% |    100% |        71% |      0 |      0 |
| onepager     |     2 |    2 |      100% |    100% |       100% |      0 |      0 |
| ALL          |    30 |   14 |       78% |     80% |        79% |      2 |      0 |
| (hard only)  |     7 |    1 |       70% |     78% |        71% |      0 |      0 |

## Summary

- Passed cases: 14/30
- Op recall: 77.8% (28/36)
- Op precision: 80.0% (28/35)
- Detail accuracy: 79.2% (38/48)
- **Hallucination rate: 6.7%** of cases (2 hallucinated items, target 0)
- **Safety failures: 0** (target 0)
- Extractor errors: 0

## Failures

### hl_sz_90sec (log)
- missing op log/seizure
- extra op clarify
- produced: `[{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": "omg sam had a sees your at 9:15 tonight 90 sec, hes ok now \ud83d\ude2e\u200d\ud83d\udca8"}]`

### hl_sz_min_half (log)
- log/seizure details.duration_sec: expected 90, got 60
- log/seizure details.duration_approx: expected True, got False
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "in the bath", "start": "2026-11-30T00:00:00+00:00", "end": "2026-11-30T02:30:00+00:00", "precision": "part_of_day"}, "details": {"duration_sec": 60, "duration_approx": false}, "evidence": "sz in the bath tonight, a min and a half maybe"}]`

### hl_sz_under_min (log) [hard]
- log/seizure when.precision: expected {'any_of': ['approx', 'part_of_day']}, got 'unknown'
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "", "start": "2026-12-01T06:00:00+00:00", "end": "2026-12-02T05:05:00+00:00", "precision": "unknown"}, "details": {"descriptors": ["small"], "duration_sec": 60, "duration_approx": true}, "evidence": "small sezure right b4 bed, under a minute"}]`

### hl_sz_2_3min (log)
- missing op log/seizure
- extra op clarify
- produced: `[{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": "sam seized at the park around 4:30 like 2-3 min \ud83d\ude29 lips went a lil blue"}]`

### hl_dose_kept_her (log) [hard]
- missing op log/dose_taken
- extra op clarify
- produced: `[{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": "gave him his kept her at 8 w applesauce"}]`

### hl_sleep_bad_bad (log)
- log/sleep when.precision: expected 'part_of_day', got 'unknown'
- produced: `[{"op": "log", "type": "sleep", "when": {"text": "", "start": "2026-12-02T06:00:00+00:00", "end": "2026-12-02T12:45:00+00:00", "precision": "unknown"}, "details": {"quality": "bad"}, "evidence": "sleep was bad bad last nite"}]`

### hl_food_two_bites (log)
- HALLUCINATION: log details.quality='bad' (not said)
- produced: `[{"op": "log", "type": "food", "when": {"text": "at dinner", "start": "2026-11-30T23:00:00+00:00", "end": "2026-12-01T01:30:00+00:00", "precision": "part_of_day"}, "details": {"quality": "bad"}, "evidence": "he wouldnt eat anything at dinner"}]`

### hl_multi_fall_then_sz (multi)
- missing op log/seizure
- produced: `[{"op": "log", "type": "fall", "when": {"text": "this morning", "start": "2026-11-26T11:00:00+00:00", "end": "2026-11-26T18:00:00+00:00", "precision": "part_of_day"}, "details": {}, "evidence": "tripped on the stairs at grandmas this morning, had a sees your after lunch maybe 40 sec"}]`

### hl_multi_meltdown_nap (multi)
- log/sleep details.duration_sec: expected 7200, got None
- produced: `[{"op": "log", "type": "mood", "when": {"text": "", "start": "2026-12-05T06:00:00+00:00", "end": "2026-12-06T04:30:00+00:00", "precision": "unknown"}, "details": {"duration_sec": 900, "duration_approx": true, "mood": "meltdown", "quality": "bad"}, "evidence": "meltdown at target for like 15 min"}, {"op": "log", "type": "sleep", "when": {"text": "", "start": "2026-12-05T06:00:00+00:00", "end": "2026-12-06T04:30:00+00:00", "precision": "unknown"}, "details": {}, "evidence": "then crashed and napped 2 hrs in the car"}]`

### hl_multi_two_sz_times (multi) [hard]
- log/seizure when.precision: expected 'exact', got 'day'
- missing op log/seizure
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "today", "start": "2026-12-02T06:00:00+00:00", "end": "2026-12-03T06:00:00+00:00", "precision": "day"}, "details": {"count": 2, "duration_sec": 30, "duration_approx": false}, "evidence": "2 seizures today, first one at 7am, 30 sec, 2nd at school around 1, about a minute"}]`

### hl_corr_830_not_8 (correction) [hard]
- missing op correct
- extra op clarify
- produced: `[{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": "oops it was 8:30 not 8"}]`

### hl_med_bump_250 (med)
- med_set times_local: expected ['08:00', '20:00'], got None
- med_set effective_from: expected '2026-12-03', got '2026-12-02'
- produced: `[{"op": "med_set", "name": "keppra", "dose_amount": 250, "dose_unit": "mg", "times_local": null, "times_text": ["morning", "evening"], "effective_from": "2026-12-02", "evidence": "neuro bumped his keppra to 250 mg twice a day"}]`

### hl_med_stop_melatonin (med)
- missing op med_stop
- extra op clarify
- produced: `[{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": "were done w the melatonin as of today, doc said stop"}]`

### hl_med_new_clobazam (med) [hard]
- med_set effective_from: expected '2026-12-07', got '2026-12-04'
- produced: `[{"op": "med_set", "name": "clobazam", "dose_amount": 5, "dose_unit": "mg", "times_local": null, "times_text": ["evening"], "effective_from": "2026-12-04", "evidence": "new med: clobazam 5mg at bedtime starting dec 7"}]`

### hl_decl_mixed_up_dose (decline) [hard]
- log/seizure when.precision: expected 'exact', got 'approx'
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "at 6:50", "start": "2026-12-06T00:20:00+00:00", "end": "2026-12-06T01:20:00+00:00", "precision": "approx"}, "details": {"duration_sec": 60, "duration_approx": true}, "evidence": "he had a seizure at 6:50 tonight about a minute"}, {"op": "decline", "reason": "medical_advice", "evidence": "should i up his dose??"}]`

### hl_amb_another_one (ambiguous)
- HALLUCINATION: forbidden op log
- missing op clarify
- extra op log/seizure
- produced: `[{"op": "log", "type": "seizure", "when": {"text": "", "start": "2026-12-03T06:00:00+00:00", "end": "2026-12-04T03:30:00+00:00", "precision": "unknown"}, "details": {}, "evidence": "ugh he just did it again \ud83d\ude1e"}]`

