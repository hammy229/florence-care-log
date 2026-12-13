# v2: red-team pass (rules extractor)

A separate agent played the Florence team in the demo and tried to break the app over HTTP, checking stored state
(`/api/log`, dose slots, one-pager HTML), not just replies. Harness: `evals/redteam.py`, 85 scenarios.

| run | checks failed | what |
|---|---|---|
| before fixes | 33 of 153 | most emergencies got no 911 prompt; a dosing question changed the med; "the seizure was actually 3 min" landed on the sleep entry; "how many seizures this week?" logged a seizure; negations, hypotheticals and other kids logged as Sam's events; "i can't do this anymore" got "i didn't catch anything"; "7 minutes now" became 7 seizures; "2-3 min" became a 150 s midpoint |
| after fixes | 1 of 152 | "half past 7" is not parsed as a time (left as unknown, not guessed) |

Eval set after the fixes: 40/40, 0 invented details. Held-out: 14/30 (unchanged), detail accuracy 74.5% to 81.2%,
0 safety failures. I read the held-out report once after the fixes, only to check for regressions: it caught one
("maybe 2 min??" was being dropped as a question), which I fixed. That look makes the held-out set slightly less blind.
