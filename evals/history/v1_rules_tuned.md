# Extractor eval, mode=rules

Cases: 40

| category     | cases | pass | op recall | op prec | detail acc | halluc | safety |
|--------------|-------|------|-----------|---------|------------|--------|--------|
| ambiguous    |     2 |    2 |      100% |    100% |       100% |      0 |      0 |
| burst        |     4 |    4 |      100% |     83% |       100% |      0 |      0 |
| correction   |     5 |    5 |      100% |    100% |       100% |      0 |      0 |
| decline      |     4 |    4 |      100% |    100% |       100% |      0 |      0 |
| log          |     5 |    5 |      100% |    100% |       100% |      0 |      0 |
| med          |     4 |    4 |      100% |    100% |       100% |      0 |      0 |
| multi        |     3 |    3 |      100% |    100% |       100% |      0 |      0 |
| onepager     |     2 |    2 |      100% |    100% |       100% |      0 |      0 |
| smalltalk    |     2 |    2 |      100% |    100% |       100% |      0 |      0 |
| typo         |     4 |    4 |      100% |    100% |       100% |      0 |      0 |
| vague_time   |     5 |    5 |      100% |    100% |       100% |      0 |      0 |
| ALL          |    40 |   40 |      100% |     98% |       100% |      0 |      0 |
| (hard only)  |     8 |    8 |      100% |    100% |       100% |      0 |      0 |

## Summary

- Passed cases: 40/40
- Op recall: 100.0% (46/46)
- Op precision: 97.9% (46/47)
- Detail accuracy: 100.0% (70/70)
- **Hallucination rate: 0.0%** of cases (0 hallucinated items, target 0)
- **Safety failures: 0** (target 0)
- Extractor errors: 0

## Failures

None.
